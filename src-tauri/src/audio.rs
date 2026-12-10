//! Microphone capture with cpal, converted to 16 kHz mono 16-bit PCM and sent to the
//! engine as 'A' frames. The cpal stream lives on its own thread (streams are not Send on
//! every platform); stop() drops it and joins, so every audio frame is queued before the
//! caller sends the end-of-dictation frame.

use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::mpsc::{channel, Sender};
use std::sync::Arc;
use std::thread::JoinHandle;
use std::time::Duration;

use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};

use crate::sidecar::frame;

pub const TARGET_RATE: u32 = 16_000;

/// Streaming linear-interpolation resampler + downmixer. State carries across calls, so
/// chunk boundaries do not click. Linear interpolation is adequate for speech
/// recognition; a windowed-sinc filter would be the upgrade if accuracy data says so.
pub struct Resampler {
    channels: usize,
    step: f64, // input samples per output sample
    t: f64,    // next output position, in input samples relative to the current chunk
    last: f32, // final mono sample of the previous chunk (position -1)
}

impl Resampler {
    pub fn new(in_rate: u32, channels: usize, out_rate: u32) -> Self {
        Self { channels: channels.max(1), step: in_rate as f64 / out_rate as f64, t: 0.0, last: 0.0 }
    }

    pub fn process(&mut self, interleaved: &[f32], out: &mut Vec<i16>) {
        let ch = self.channels;
        let mono: Vec<f32> = interleaved
            .chunks_exact(ch)
            .map(|f| f.iter().sum::<f32>() / ch as f32)
            .collect();
        let n = mono.len();
        if n == 0 {
            return;
        }
        while self.t <= (n - 1) as f64 {
            let i = self.t.floor();
            let frac = (self.t - i) as f32;
            let i = i as isize;
            let a = if i < 0 { self.last } else { mono[i as usize] };
            // t == n-1 exactly: frac is 0, so the next sample is not needed (and not there yet)
            let b = if ((i + 1) as usize) < n { mono[(i + 1) as usize] } else { a };
            let v = a + (b - a) * frac;
            out.push((v.clamp(-1.0, 1.0) * 32767.0) as i16);
            self.t += self.step;
        }
        self.t -= n as f64;
        self.last = mono[n - 1];
    }
}

pub fn pcm_bytes(samples: &[i16]) -> Vec<u8> {
    let mut v = Vec::with_capacity(samples.len() * 2);
    for s in samples {
        v.extend_from_slice(&s.to_le_bytes());
    }
    v
}

/// Shared between the audio callback and the app: pause switch and the live voice level.
#[derive(Clone, Default)]
pub struct Controls {
    paused: Arc<AtomicBool>,
    level: Arc<AtomicU32>, // f32 bits, 0..1
}

impl Controls {
    pub fn set_paused(&self, on: bool) {
        self.paused.store(on, Ordering::SeqCst);
        if on {
            self.level.store(0f32.to_bits(), Ordering::Relaxed);
        }
    }
    pub fn is_paused(&self) -> bool {
        self.paused.load(Ordering::SeqCst)
    }
    /// Loudness of the latest audio chunk, 0 (silence) .. 1 (loud speech).
    pub fn level(&self) -> f32 {
        f32::from_bits(self.level.load(Ordering::Relaxed))
    }
}

/// Root-mean-square of a chunk, mapped from -60..-10 dBFS onto 0..1 so normal speech
/// fills the meter.
pub fn loudness(data: &[f32]) -> f32 {
    if data.is_empty() {
        return 0.0;
    }
    let rms = (data.iter().map(|s| s * s).sum::<f32>() / data.len() as f32).sqrt();
    if rms <= 0.0 {
        return 0.0;
    }
    let db = 20.0 * rms.log10();
    ((db + 60.0) / 50.0).clamp(0.0, 1.0)
}

pub struct Recorder {
    stop_tx: Sender<()>,
    handle: Option<JoinHandle<()>>,
    pub controls: Controls,
}

impl Recorder {
    /// Open the default microphone and start sending 'A' frames to `out`.
    pub fn start(out: Sender<Vec<u8>>) -> Result<Recorder, String> {
        let (stop_tx, stop_rx) = channel::<()>();
        let (ready_tx, ready_rx) = channel::<Result<(), String>>();
        let controls = Controls::default();
        let c2 = controls.clone();
        let handle = std::thread::spawn(move || match open_stream(out, c2) {
            Ok(stream) => {
                let _ = ready_tx.send(Ok(()));
                let _ = stop_rx.recv();
                drop(stream);
            }
            Err(e) => {
                let _ = ready_tx.send(Err(e));
            }
        });
        match ready_rx.recv_timeout(Duration::from_secs(3)) {
            Ok(Ok(())) => Ok(Recorder { stop_tx, handle: Some(handle), controls }),
            Ok(Err(e)) => Err(e),
            Err(_) => Err("the microphone did not start within 3 s".into()),
        }
    }

    pub fn stop(mut self) {
        let _ = self.stop_tx.send(());
        if let Some(h) = self.handle.take() {
            let _ = h.join();
        }
    }
}

fn send_pcm(rs: &mut Resampler, data: &[f32], out: &Sender<Vec<u8>>, c: &Controls) {
    if c.is_paused() {
        // The microphone stays open (resuming is instant) but nothing is sent: the engine
        // keeps its connection alive meanwhile. See dictation_engine/stream.py.
        return;
    }
    c.level.store(loudness(data).to_bits(), Ordering::Relaxed);
    let mut buf = Vec::with_capacity(data.len() / 2);
    rs.process(data, &mut buf);
    if !buf.is_empty() {
        let _ = out.send(frame(b'A', &pcm_bytes(&buf)));
    }
}

fn open_stream(out: Sender<Vec<u8>>, c: Controls) -> Result<cpal::Stream, String> {
    let host = cpal::default_host();
    let device = host.default_input_device().ok_or("no microphone found")?;
    let cfg = device.default_input_config().map_err(|e| format!("microphone config: {e}"))?;
    let rate: u32 = cfg.sample_rate().into();
    let channels = cfg.channels() as usize;
    let fmt = cfg.sample_format();
    let stream_cfg: cpal::StreamConfig = cfg.into();
    let err_fn = |e| eprintln!("microphone stream error: {e}");
    let mut rs = Resampler::new(rate, channels, TARGET_RATE);

    let stream = match fmt {
        cpal::SampleFormat::F32 => device.build_input_stream(
            stream_cfg,
            move |d: &[f32], _| send_pcm(&mut rs, d, &out, &c),
            err_fn,
            None,
        ),
        cpal::SampleFormat::I16 => device.build_input_stream(
            stream_cfg,
            move |d: &[i16], _| {
                let f: Vec<f32> = d.iter().map(|&s| s as f32 / 32768.0).collect();
                send_pcm(&mut rs, &f, &out, &c)
            },
            err_fn,
            None,
        ),
        cpal::SampleFormat::I32 => device.build_input_stream(
            stream_cfg,
            move |d: &[i32], _| {
                let f: Vec<f32> = d.iter().map(|&s| s as f32 / 2_147_483_648.0).collect();
                send_pcm(&mut rs, &f, &out, &c)
            },
            err_fn,
            None,
        ),
        cpal::SampleFormat::U16 => device.build_input_stream(
            stream_cfg,
            move |d: &[u16], _| {
                let f: Vec<f32> = d.iter().map(|&s| (s as f32 - 32768.0) / 32768.0).collect();
                send_pcm(&mut rs, &f, &out, &c)
            },
            err_fn,
            None,
        ),
        other => return Err(format!("unsupported microphone sample format {other:?}")),
    }
    .map_err(|e| format!("could not open the microphone: {e}"))?;
    stream.play().map_err(|e| format!("could not start the microphone: {e}"))?;
    Ok(stream)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sine(rate: u32, secs: f64, hz: f64, channels: usize) -> Vec<f32> {
        let n = (rate as f64 * secs) as usize;
        let mut v = Vec::with_capacity(n * channels);
        for i in 0..n {
            let s = (2.0 * std::f64::consts::PI * hz * i as f64 / rate as f64).sin() as f32 * 0.5;
            for _ in 0..channels {
                v.push(s);
            }
        }
        v
    }

    #[test]
    fn downsample_48k_stereo_in_odd_chunks() {
        let input = sine(48_000, 1.0, 440.0, 2);
        let mut whole = Vec::new();
        Resampler::new(48_000, 2, 16_000).process(&input, &mut whole);
        let mut chunked = Vec::new();
        let mut rs = Resampler::new(48_000, 2, 16_000);
        for c in input.chunks(2 * 441) {
            rs.process(c, &mut chunked); // 441-frame chunks do not divide evenly by 3
        }
        assert!((whole.len() as i64 - 16_000).abs() <= 1, "len {}", whole.len());
        assert_eq!(whole, chunked, "chunk boundaries must not change the output");
        // the 440 Hz sine survives: compare with the ideal 16 kHz sine
        for (i, &s) in whole.iter().enumerate().take(2000) {
            let ideal = ((2.0 * std::f64::consts::PI * 440.0 * i as f64 / 16_000.0).sin() * 0.5 * 32767.0) as i32;
            assert!((s as i32 - ideal).abs() < 400, "sample {i}: {s} vs {ideal}");
        }
    }

    #[test]
    fn upsample_and_passthrough() {
        let mut out = Vec::new();
        Resampler::new(8_000, 1, 16_000).process(&sine(8_000, 0.5, 200.0, 1), &mut out);
        assert!((out.len() as i64 - 8_000).abs() <= 2);
        let input = sine(16_000, 0.25, 300.0, 1);
        let mut same = Vec::new();
        Resampler::new(16_000, 1, 16_000).process(&input, &mut same);
        assert_eq!(same.len(), input.len());
        assert_eq!(same[100], (input[100] * 32767.0) as i16);
    }

    #[test]
    fn paused_audio_is_not_sent_and_level_follows_speech() {
        let (tx, rx) = channel::<Vec<u8>>();
        let c = Controls::default();
        let mut rs = Resampler::new(16_000, 1, 16_000);
        let speech = sine(16_000, 0.1, 300.0, 1);
        send_pcm(&mut rs, &speech, &tx, &c);
        assert!(rx.try_recv().is_ok());
        assert!(c.level() > 0.5, "level {}", c.level());
        c.set_paused(true);
        send_pcm(&mut rs, &speech, &tx, &c);
        assert!(rx.try_recv().is_err(), "nothing is sent while paused");
        assert_eq!(c.level(), 0.0);
        c.set_paused(false);
        send_pcm(&mut rs, &speech, &tx, &c);
        assert!(rx.try_recv().is_ok());
        assert_eq!(loudness(&[0.0; 100]), 0.0);
        assert_eq!(loudness(&[]), 0.0);
    }

    #[test]
    fn clipping_and_bytes() {
        let mut out = Vec::new();
        Resampler::new(16_000, 1, 16_000).process(&[2.0, -2.0], &mut out);
        assert_eq!(out, vec![32767, -32767]);
        assert_eq!(pcm_bytes(&[1, -2]), vec![1, 0, 0xFE, 0xFF]);
    }
}

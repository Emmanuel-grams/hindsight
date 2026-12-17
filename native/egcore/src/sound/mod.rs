//! Hindsight's sound, in Rust (it was native/egcapture.c and its headers): the devices and captures, the meters, the
//! maths on sound (dsp), the filters (fx), playback and hearing yourself (playback), and what was Python's: the feeds
//! that write each track into FFmpeg's pipe (pump) and the programs' mix (mix). Every function Python calls keeps the C
//! library's name, arguments and answers (`egc_*`); the pump and the mix are `egs_*`.

pub(crate) mod api;
pub mod capture;
pub mod dsp;
pub mod fx;
pub mod meter;
pub mod mix;
pub mod playback;
#[cfg(feature = "probe")]
mod probe;
pub mod pump;
pub(crate) mod voice;
mod win;

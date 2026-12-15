//! Compatibility handle. All handles reference the one native engine.
pub struct AudioPipeline;
impl AudioPipeline {
    pub fn new() -> Result<Self, String> {
        Ok(Self)
    }
    pub fn start(&self) -> Result<(), String> {
        crate::audio_engine::start()
    }
    pub fn stop(&self) {
        crate::audio_engine::stop()
    }
    pub fn is_voice_active(&self) -> bool {
        crate::audio_engine::active()
    }
    pub fn get_audio_level(&self) -> f32 {
        crate::audio_engine::level()
    }
    pub fn is_running(&self) -> bool {
        crate::audio_engine::running()
    }
}

import importlib.util
import os
import threading

from ..LoaderEnums import ContentTypeEnums, LoaderEnums, TranscriptionProviderEnums
from ..LoaderInterface import LoaderError, LoaderInterface, Section, clean_text

AUDIO_EXTENSIONS = ("mp3", "wav", "m4a", "aac", "ogg", "oga", "opus", "flac", "wma",
                    "aiff", "aif", "amr", "mpga", "weba")
VIDEO_EXTENSIONS = ("mp4", "m4v", "mov", "mkv", "avi", "webm", "wmv", "flv", "mpeg",
                    "mpg", "3gp", "m2ts")

_local_models = {}
_local_models_lock = threading.Lock()


class AudioLoader(LoaderInterface):
    """Audio and video, transcribed into timestamped segments (one section
    each, with ``start_time``/``end_time`` in seconds).

    TRANSCRIPTION_PROVIDER picks the engine:
    - LOCAL: faster-whisper on this machine (uv sync --extra audio). It
      decodes audio and video with the FFmpeg libraries bundled in PyAV.
      TRANSCRIPTION_MODEL is a Whisper size (tiny, base, small, medium,
      large-v3, turbo) or a CTranslate2 model path; it is downloaded from
      Hugging Face on first use.
    - OPENAI: an OpenAI-compatible /audio/transcriptions endpoint
      (TRANSCRIPTION_URL, TRANSCRIPTION_API_KEY; default model whisper-1).
    """

    LOADER = LoaderEnums.AUDIO
    EXTENSIONS = AUDIO_EXTENSIONS + VIDEO_EXTENSIONS
    CONTENT_TYPE = ContentTypeEnums.TRANSCRIPT
    EXTRA = "audio"
    DESCRIPTION = "Audio and video, transcribed with timestamps (Whisper)"

    LOCAL_DEFAULT_MODEL = "base"
    API_DEFAULT_MODEL = "whisper-1"
    API_DEFAULT_URL = "https://api.openai.com/v1"
    API_TIMEOUT = 600

    @classmethod
    def _provider(cls, settings) -> TranscriptionProviderEnums:
        value = getattr(settings, "TRANSCRIPTION_PROVIDER", None) or "LOCAL"
        try:
            return TranscriptionProviderEnums(str(value).upper())
        except ValueError:
            supported = [p.value for p in TranscriptionProviderEnums]
            raise LoaderError(f"Unsupported TRANSCRIPTION_PROVIDER '{value}'. Supported: {supported}")

    @classmethod
    def missing_requirements(cls, settings=None):
        if cls._provider(settings) == TranscriptionProviderEnums.OPENAI:
            if not getattr(settings, "TRANSCRIPTION_API_KEY", None) and \
                    not getattr(settings, "TRANSCRIPTION_URL", None):
                return ["TRANSCRIPTION_API_KEY (or TRANSCRIPTION_URL for a local server)"]
            return []
        if importlib.util.find_spec("faster_whisper") is None:
            return ["Python packages ['faster_whisper'] (uv sync --extra audio), or "
                    "TRANSCRIPTION_PROVIDER=OPENAI"]
        return []

    def load(self, file_path: str, file_name: str):
        if self._provider(self.settings) == TranscriptionProviderEnums.OPENAI:
            segments, language, duration = self._transcribe_api(file_path, file_name)
        else:
            segments, language, duration = self._transcribe_local(file_path)

        sections = [Section(text=clean_text(text), start_time=round(start, 2),
                            end_time=round(end, 2)) for start, end, text in segments
                    if text and text.strip()]
        if not sections:
            raise LoaderError("No speech was found in the file.")
        return self._document(sections, language=language, duration=duration)

    # ------------------------- engines -------------------------

    def _transcribe_local(self, file_path: str):
        model = self._local_model()
        try:
            segments, info = model.transcribe(file_path, vad_filter=True)
            segments = [(s.start, s.end, s.text) for s in segments]
        except Exception as error:  # PyAV raises its own error types
            raise LoaderError(f"The audio could not be decoded: {error}")
        return segments, info.language, round(info.duration, 2)

    def _local_model(self):
        from faster_whisper import WhisperModel

        name = self._setting("TRANSCRIPTION_MODEL", None) or self.LOCAL_DEFAULT_MODEL
        device = self._setting("TRANSCRIPTION_DEVICE", None) or "auto"
        with _local_models_lock:
            key = (name, device)
            if key not in _local_models:
                self.logger.info(f"Loading Whisper model '{name}' ({device})")
                _local_models[key] = WhisperModel(name, device=device, compute_type="default")
            return _local_models[key]

    def _transcribe_api(self, file_path: str, file_name: str):
        import httpx

        url = (self._setting("TRANSCRIPTION_URL", None) or self.API_DEFAULT_URL).rstrip("/")
        model = self._setting("TRANSCRIPTION_MODEL", None) or self.API_DEFAULT_MODEL
        api_key = self._setting("TRANSCRIPTION_API_KEY", None)
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        data = {"model": model, "response_format": "verbose_json",
                "timestamp_granularities[]": "segment"}
        try:
            with open(file_path, "rb") as f:
                response = httpx.post(f"{url}/audio/transcriptions", headers=headers,
                                      data=data, files={"file": (os.path.basename(file_name), f)},
                                      timeout=self.API_TIMEOUT)
            if response.status_code == 400 and "response_format" in response.text:
                # Models without verbose_json (gpt-4o-transcribe): text only.
                with open(file_path, "rb") as f:
                    response = httpx.post(f"{url}/audio/transcriptions", headers=headers,
                                          data={"model": model, "response_format": "json"},
                                          files={"file": (os.path.basename(file_name), f)},
                                          timeout=self.API_TIMEOUT)
            response.raise_for_status()
            result = response.json()
        except httpx.HTTPStatusError as error:
            raise LoaderError(f"The transcription service rejected the file "
                              f"({error.response.status_code}): {error.response.text[:300]}")
        except (httpx.HTTPError, ValueError) as error:
            raise LoaderError(f"The transcription service failed: {error}")

        segments = [(s.get("start", 0.0), s.get("end", 0.0), s.get("text", ""))
                    for s in result.get("segments") or []]
        if not segments and result.get("text"):
            duration = float(result.get("duration") or 0.0)
            segments = [(0.0, duration, result["text"])]
        return segments, result.get("language"), result.get("duration")

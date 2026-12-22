# Custom agent image: stock Hermes + things that must SURVIVE container
# recreation. Built once on the host, then:
#   docker build -t hermes-agent-voice hub-image/
#   export HERMES_AGENT_IMAGE=hermes-agent-voice   (hub picks it up)
#
# NOTE: verify at build time that uv resolves (command -v uv || the sealed
# store path). If the image moves it, the build fails loudly — adjust here.
FROM nousresearch/hermes-agent

# Voice transcription. ffmpeg is ALREADY in the base image (pm-managed,
# build-time version-checked) — only the ASR engine is missing.
# mlx-whisper (the Mac stack) is Apple-Silicon/Metal-only; the Linux
# equivalent is faster-whisper (CTranslate2, CPU now, CUDA later).
RUN UV=$(command -v uv || echo /opt/hermes/tools/uv) && \
    "$UV" pip install --python /opt/hermes/.venv/bin/python \
        faster-whisper==1.2.1 && \
    /opt/hermes/.venv/bin/python -c "import faster_whisper; print('faster-whisper', faster_whisper.__version__, 'OK')"

# Model weights do NOT live here — they go in the shared host-mounted cache
# (HERMES_MODEL_DIR -> /opt/hermes/models, HF_HOME) so every user container
# reuses one download instead of each pulling ~1.5GB. See README.

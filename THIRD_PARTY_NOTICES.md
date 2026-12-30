# Third-party software and models

This repository contains **no third-party code, binaries or model files**. The
setup script downloads them onto your computer from their publishers, and each
stays under its own licence. The MIT licence in `LICENSE` covers only the files
in this repository.

| Component | Used for | Licence | Source |
|---|---|---|---|
| Kokoro-82M model weights and voices | narration | Apache-2.0 (model card) | https://huggingface.co/hexgrad/Kokoro-82M |
| Kokoro ONNX model files (`kokoro-v1.0.onnx`, `voices-v1.0.bin`) | the downloaded files | published with kokoro-onnx | https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0 |
| kokoro-onnx | running the model | MIT | https://github.com/thewh1teagle/kokoro-onnx |
| phonemizer | text to phonemes | **GPL-3.0** | https://github.com/bootphon/phonemizer |
| espeakng-loader, which bundles eSpeak NG | phoneme engine | wrapper MIT; eSpeak NG **GPL-3.0** | https://github.com/thewh1teagle/espeakng-loader, https://github.com/espeak-ng/espeak-ng |
| imageio-ffmpeg, which bundles an FFmpeg build with libx264 | encoding | wrapper BSD-2-Clause; the FFmpeg build is **GPL-3.0** (`--enable-gpl --enable-version3`, as checked on the Windows build) | https://github.com/imageio/imageio-ffmpeg, https://ffmpeg.org/legal.html |
| Playwright and Chromium | recording | Apache-2.0; Chromium is BSD-3-Clause and others | https://github.com/microsoft/playwright-python |
| ONNX Runtime | model inference | MIT | https://github.com/microsoft/onnxruntime |
| NumPy | audio and video arrays | BSD-3-Clause | https://numpy.org |
| Pillow | frame composition | MIT-CMU | https://python-pillow.org |
| soundfile, which bundles libsndfile | WAV files | BSD-3-Clause; libsndfile LGPL-2.1 | https://github.com/bastibe/python-soundfile |
| psutil | memory measurement | BSD-3-Clause | https://github.com/giampaolo/psutil |
| certifi | certificates for the model download | MPL-2.0 | https://github.com/certifi/python-certifi |

Indirect dependencies are listed in `skills/video-guide/constraints.txt`.

Because the narration and encoding tools include GPL components, check those
licences before you **redistribute** an installed runtime, for example inside a
container image or an installer. H.264 and AAC may also be covered by patents in
some countries. This file is a summary, not legal advice.

The video encodes text in whatever font the system provides (Segoe UI, Arial,
DejaVu Sans or Liberation Sans); no font is included here.

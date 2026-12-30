---
description: Create an instructional feature-guide video with AI narration (storyboard approval, recording, MP4)
---

Load the video-guide skill using the skill tool.

Video guide request: $ARGUMENTS

Follow the skill workflow exactly:
1. Read-only feature discovery in the current project (verify real behaviour; never invent functionality).
2. Create guides/<guide-slug>/storyboard.md and guide-config.json (defaults: 1920x1080, 15 fps, af_sarah, speed 1.0, CRF 20) and present the storyboard for approval. Do not generate narration or record before approval.
3. After approval, run narration, recording, and assembly as separate sequential processes using the shared runtime scripts from the skill.
4. Verify duration/codecs, audio completeness, synchronization, and expected outcomes; report measurements and anything requiring manual playback review.

Safety: dev/test environments and fictional data only; never record production or confidential data without explicit authorization; do not modify application source, commit, push, deploy, or stop unrelated services. Artifacts go under guides/<guide-slug>/ relative to the current project (scenes/ per scene, artifacts/ for intermediates) unless the user requests an output override.

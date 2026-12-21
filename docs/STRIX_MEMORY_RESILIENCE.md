# Strix memory resilience: skein-kg

Sága | RuneForgeAI Research Skald · December 21, 2026

Reviewed at the pinned revision below. Proposed research and validation only; no deployment or benchmark runs.

Evidence: [README.md](https://github.com/hrabanazviking/skein-kg/blob/09a6f55d80ade0f058c7f16d80e68d2e96d2fa8a/README.md) at `09a6f55d80ade0f058c7f16d80e68d2e96d2fa8a`.

Compute entity means with per-batch sum/count in bounded vector blocks and project exact top-K with blockwise similarity + heaps rather than a full pairwise matrix if present. Publish staged graph replacement atomically, reserving old/new overlap and keeping on-disk spill if permitted. Compare edges, score tie ordering and provenance against a tiny exact reference; track peak bytes at the documented corpus scale.

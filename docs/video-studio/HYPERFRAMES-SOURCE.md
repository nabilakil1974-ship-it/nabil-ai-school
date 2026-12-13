# HyperFrames vendor source

NABIL AI video-studio integration tracks the upstream HyperFrames project as a Git submodule.

- Upstream: https://github.com/heygen-com/hyperframes
- Pinned upstream commit: f008695769a8a5c2365f4c12c1d79da51d8a9f4d
- License: Apache-2.0 (review upstream LICENSE and bundled dependency licenses before distribution)
- Local path after cloning with submodules: vendor/hyperframes

This is the complete upstream source repository reference, not a copied HeyGen-hosted Studio service or its cloud AI credits. To fetch the source locally use:

```bash
git submodule update --init --recursive
```

The HyperFrames monorepo includes its Studio, Studio server, engine, producer, player, parsers, and packages. It is not yet wired into NABIL AI's existing web application or Render deployment. That integration requires a separate adapter, build/runtime configuration, and deployment/resource testing.

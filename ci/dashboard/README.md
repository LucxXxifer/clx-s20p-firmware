# Reviewed QuickStart dashboard adapters

These files package the dashboard repair separately from private router settings.
They change only authenticated successful GET responses for the three reviewed
status/statistics/ports endpoints. Other requests retain the upstream behavior.
The adapters read the actual default route, interface RX/TX counters and netifd
USB carrier state; missing measurements return an explicit error.

## Sources and preparation stage

- Frontend and template: `kenzok8/small-package`, package
  `luci-app-quickstart`, reviewed at
  `f24f036` (2026-11-28). Upstream 0.18.0 split the single-bundle
  `index.js` into an ES-module loader stub plus `app.js` (Vue 3 UI),
  `vendor.js`, `card-runtime-v1.js`, `FastnetInstallDialog.js` and
  `installClient.js`. The frontend is shipped **unmodified**: the builder
  verifies the app.js source hash and copies the bytes through, with no
  local transform. (An earlier rebase added metadata-gated traffic labels
  and a WAN DNS read-only guard; both were removed by decision on
  2026-11-29, so the dashboard behaves exactly as upstream ships it.)
  Its Makefile declares Apache-2.0; the repository license is retained in
  `LICENSE-quickstart`. The minified upstream chunks are downloaded by
  the feed process and are not vendored here. The old frontend test
  fixture (`tests/frontend-fixture.js`) is no longer used by any test and
  is kept only because the push tooling cannot delete files.
- Controller: xiaobao's MIT-licensed `istore_backend.lua`, obtained by the
  wrapper from
  `https://gist.github.com/puteulanus/1c180fae6bccd25e57eb6d30b7aa28aa`, followed
  by the existing `wrt_core/patches/istore_backend-lua.patch`. Its copyright
  header is retained; see `LICENSE-controller`.
- Local modifications: `s20p_dashboard.lua`, `s20p_ports.lua`, the bounded
  controller response adapter and the JS cache version suffix. The Lua
  adapters still serve `dashboardAdapter` metadata in the status and
  statistics responses, but the upstream frontend does not consume it.
  Authentication and network configuration are preserved.

`ci/dashboard.py prepare` runs **after** `apply_custom_feed_patches()`. Therefore
the JS input already includes the existing appfilter link, DSA link-state and
disk-manager link corrections. The template input is still feed source, with
`PKG_VERSION` placeholders, rather than the version-substituted installed file.
The reviewed raw template SHA256 is
`5fb793c4a29900a8aa259e8374e43508a53b3bda060df9ec91022a497b57db39`;
the reviewed app.js source SHA256 is
`c55b5cff26691c597eefe43fec5b58510019181f44f6b523b18b6d056f06a2ce`;
the installed frontend SHA256 is the same value, because the builder ships
the bytes unmodified.
The loader stub, vendor chunk, card runtime, Fastnet install dialog and
install client are pinned as-is:
`aa8e96540810ea6069c28a19eea88e292b93741c78d4adbe7d88a69bc68e80d7`,
`670745755c2ac95eb204b587270c4c4d72c17004d26f00359e5dc31d3e6a8b4a`,
`74adb16e5710e4206768873ef583cf8410fb2a970ab7b8df28bb177275c02d9c`,
`a0da347ad615517536f1940e125898615ea1a8398011e632a0b7af41c18cef1b`,
`69093162e54859c3a4665915ad302272ce8254b8436253144a16d03d61edb734`.

Source drift stops preparation before any adapter file is written. A new
frontend/template requires reviewing the new bundle and re-pinning it;
replacing a hash alone is not an acceptable update. The image and release
gates bind all ten installed files to exact reviewed bytes and the same
SquashFS digest.

## Checks

```sh
python3 -m unittest discover -s ci/tests -p 'test_dashboard.py' -v
node --test ci/dashboard/frontend-test.cjs
for test in ci/dashboard/tests/test_*.lua; do lua5.1 "$test"; done
```

These checks cover source drift, authentication boundaries, truthful statistics,
DNS read-only behavior, USB carrier evidence and payload integrity. They do not
replace target-device/browser acceptance after flashing a candidate.

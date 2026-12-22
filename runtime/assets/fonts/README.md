# Packaged fonts

These faces are installed with Vellum so imported designs use deterministic
text measurement and fallback. All fonts use the SIL Open Font License 1.1.

| File | Version | SHA-256 | Source |
|---|---|---|---|
| `Inter-Regular.ttf` | `4.001;git-9221beed3` | `40d692fce188e4471e2b3cba937be967878f631ad3ebbbdcd587687c7ebe0c82` | https://github.com/rsms/inter |
| `Jost-Regular.ttf` | `3.710` | `c3143e923ed1ca7bdf27f96c351fbafaebcbd3cf3f4c2d30d03e6c7f98e73d7a` | https://github.com/indestructible-type/Jost |
| `Jost-Medium.ttf` | `3.710` | `d6ff7726ec21576cf2fdac55080b2d43832780fa981f03f0b66d2723a7c1ea09` | https://github.com/indestructible-type/Jost |
| `Jost-SemiBold.ttf` | `3.710` | `a63c8d75600a2d42e0e152e4c4810474a90a0b93206f47530a741dbb78a9e571` | https://github.com/indestructible-type/Jost |
| `Jost-Bold.ttf` | `3.710` | `3e49280c154002dcbab4344a77ad291d5587d4157b24b5a02341f68cccd24615` | https://github.com/indestructible-type/Jost |
| `NotoSansArabic-Variable.ttf` | `google/fonts@038b637da7b3fd956a4ed93ffc607c3d5e4ce172` | `63111b5b2e074dd48cc67692e0a2726d86ee94c1c37fe8598257b7b4e87e869e` | https://github.com/google/fonts/tree/038b637da7b3fd956a4ed93ffc607c3d5e4ce172/ofl/notosansarabic |
| `NotoSansJP-Variable.ttf` | `google/fonts@038b637da7b3fd956a4ed93ffc607c3d5e4ce172` | `c2f3b4d463500a2ddcd3849cded1fceeb9fd6d1c32e6cbecd568453ba50fc68f` | https://github.com/google/fonts/tree/038b637da7b3fd956a4ed93ffc607c3d5e4ce172/ofl/notosansjp |

The source faces are tracked in Pulp `external/fonts` and imported into the
Vellum runtime asset layout. The bracket-free names keep asset lookup stable
for package consumers.

# 0049: Widevine in RTP Play through castLabs ECS

Status: Proposed (my call, 2026-11-29, from the owner's "no program works, all are Widevine protected")

## Context

Most of RTP Play's on-demand series, films and documentaries are Widevine DASH with a DRMtoday licence. Stock Electron has no content decryption module, so RTP Play could only offer the clear ones. A spike (2026-11-29) played a protected episode anonymously on Linux x64 in castLabs Electron for Content Security (ECS): DRMtoday licensed a software-only Linux client, as it does desktop Chrome on Linux, with the same licence request rtp.pt's own player sends.

## Decision

RTP Play builds on castLabs ECS (MIT, github.com/castlabs/electron-releases, the `+wvcus` Linux build) instead of stock Electron, and plays protected episodes with shaka-player and the licence request rtp.pt's player makes. The Widevine CDM is not shipped: ECS downloads it from Google's component updater on first start and keeps it updated in the app's profile, which the image keeps on its persistent home. Rejected: bundling the CDM ourselves (needs our own codec licence and Google's agreement), and a full Chrome or Chromium with Widevine (no app of our own, and the same CDM question). Credited in the app's README and third-party.yaml.

## Consequences

- First start needs the internet for the 21 MB CDM download; after that the profile has it.
- Linux has no VMP, so this keeps working only while DRMtoday licenses unverified Linux clients. If RTP raises the security level, protected episodes stop and the clear ones still play.
- Only Linux. A Windows or Mac build would need castLabs' free EVS signing.
- The ECS release is pinned like any other part and moved up deliberately.

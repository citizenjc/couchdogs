# 0050: RTP Play uses castLabs ECS for Widevine

Status: Accepted.

## Context

Most RTP Play programmes are protected: today the app says protected playback
is not supported. The site serves FairPlay HLS for Apple and Widevine DASH for
other browsers, with a DRMtoday licence request that needs no account. Stock
Electron has no Widevine CDM, so the app cannot open the DASH renditions.

## Decision

The RTP Play image only moves to castLabs' Electron for Content Security
(v45.2.1+wvcus, pinned by sha256) and the app plays Widevine DASH with
shaka-player. Other Couchdogs images stay on stock Electron.

## Consequences

The CDM is downloaded from Google by `components.whenReady()` on first launch
(21 MB) and kept in the app's profile, not in the image. castLabs' ECS terms and
EULA apply to this image. Widevine on Linux is L3 software decryption only, so
no protected HD/4K guarantee; the spike decoded 1280x720. FairPlay items stay
unsupported, and stock Electron builds keep the existing message.

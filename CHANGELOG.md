# Changelog

All notable changes to Multimedia Auto Tool are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow SemVer.

## [Unreleased]

## [1.0.1] - 2026-12-06

> Bản sửa lỗi: trình đọc màn hình đọc đúng tên các nút chỉ có biểu tượng (Huỷ, Thử lại, Mở thư mục, Xoá).

### Fixed

- Screen readers now announce icon-only buttons (Cancel, Retry, Open folder, Remove, Clear) by name instead of just "button".

## [1.0.0] - 2026-12-03

> Bản phát hành đầu tiên: tải video và âm thanh từ YouTube, Facebook, TikTok và hơn 1000 trang; chuyển đổi video và âm thanh (4K, không suy hao, Hi-Res, tăng tốc GPU); cập nhật ứng dụng và thành phần xử lý bằng một nút; giao diện Việt/Anh, Sáng/Tối/Tự động.

First public release.

### Added

- Download video and audio from YouTube, Facebook (video, Reel, Watch), TikTok, Instagram, X, Vimeo, SoundCloud and 1000+ other sites supported by yt-dlp.
- Video downloads up to 4K 2160p (Best available, 2160p, 1440p, 1080p, 720p, 480p, 360p) as MP4, MKV or WebM.
- Audio downloads as MP3 320 kbps, M4A (AAC), FLAC, WAV or Opus.
- Link analysis before downloading: title, channel, length and available qualities.
- Download options: whole playlist, subtitles (vi, en), embedded thumbnail, speed limit and a cookies file for sign-in-only content (e.g. Facebook Reels in private groups).
- Download and convert queues with parallel jobs, progress, speed and time left, plus Cancel, Retry, Open folder and Remove.
- Cancelling a job stops all of its child processes and deletes its partial files.
- Common download errors explained in plain language (sign-in required, private video, region-blocked, unsupported link, outdated engine).
- Video conversion presets: MP4 H.264, MP4 H.265 / HEVC, MKV, WebM VP9, AV1 (SVT), GIF and audio only.
- Video options: resolution up to 4K 2160p, frame rate (24 / 30 / 60 fps), quality level and trimming (from / to).
- Hardware-accelerated encoding with NVIDIA NVENC, Intel Quick Sync and AMD AMF, detected by a one-frame test encode, with automatic CPU fallback.
- Audio conversion presets: MP3 320 kbps, AAC / M4A 256 kbps, FLAC Lossless, WAV PCM (16 / 24 / 32-bit), ALAC, Opus 160 kbps and OGG Vorbis.
- Hi-Res audio output at up to 96 / 192 kHz and 24-bit, with Lossless / Hi-Res badges and a warning when upsampling a lossy source.
- Optional loudness normalization for audio.
- Drag-and-drop of files and folders on the Convert page; converted files never overwrite existing ones.
- One-click app update from GitHub Releases, with SHA-256 verification and automatic restart.
- One-click engine update for yt-dlp, ffmpeg / ffprobe and deno.
- Optional update check on start-up, with a red dot in the sidebar when an update is available.
- English and Vietnamese UI, switchable instantly without a restart (defaults to the Windows language).
- Light, Dark and Auto themes; Auto follows the Windows setting live.
- About page with app version, release date, author, engine versions, update check and log folder shortcut.
- Per-user Windows installer (no admin rights, English / Vietnamese) that installs a single copy of the engines, and a portable zip that uses its bundled engines in place, each with a `.sha256` checksum.
- In the portable version, the app update button opens the release page instead of running the installer.
- Third-party license texts in a `licenses` folder next to the exe, and the matching FFmpeg source code (`ffmpeg-source-<commit>.tar.gz`) attached to every release.

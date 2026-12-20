# Changelog

All notable changes to Download (formerly Multimedia Auto Tool) are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow SemVer.

## [Unreleased]

## [1.0.4] - 2026-12-20

> Ứng dụng có tên mới là "Download" (tên cũ: Multimedia Auto Tool) và logo mới. Cài đặt, tệp đã tải và cách cập nhật giữ nguyên.

### Changed

- The app is now called "Download" (formerly Multimedia Auto Tool): window, About page, installer, Start menu and desktop shortcuts. The update replaces the old shortcuts. Settings, downloaded files, the program folder and the names of the release files stay the same.
- New logo, with a simpler drawing for small icon sizes.
- The Download page is called "Downloads" in English, so it is not confused with the app name.

## [1.0.3] - 2026-12-18

> Thêm tuỳ chọn "Dễ chia sẻ (H.264)" ở trang Tải xuống (mặc định tắt): video tải về luôn là MP4 H.264 + AAC, dành cho các ứng dụng không nhận VP9, AV1 hoặc HEVC, ví dụ WhatsApp. Tải được khi phần mềm diệt virus hoặc mạng công ty quét kết nối HTTPS.

### Added

- "Easy to share (H.264)" checkbox on the Download page, for video downloads, off by default. Some sites serve VP9, AV1 or HEVC in an `.mp4` file, which some apps, such as WhatsApp, refuse. With the option on, the result is always an MP4 with H.264 video and AAC audio: the app prefers an H.264 version from the site and converts after the download when there is none. Files that already fit are not re-encoded.
  - The resolution can be lower than "Best available", and converting takes extra time because it runs on the CPU.
  - File names get " (H.264)" before the extension, so they do not clash with an earlier download of the same video.
  - If the conversion fails, the downloaded file is kept and the app says so.

### Fixed

- Analyzing and downloading no longer fail with a certificate error when antivirus software (e.g. Avast) or a company network inspects HTTPS connections. The download engine now also trusts the root certificates that Windows trusts; certificates are still verified.
- A remaining certificate error now names the usual cause instead of a general network error.
- A very long file name or link no longer stretches the "Show details" window beyond the screen.

## [1.0.2] - 2026-12-14

> Tải video từ Threads; trang Tải xuống cho biết liên kết thuộc nền tảng nào, trang Giới thiệu liệt kê các nền tảng hỗ trợ; chọn chất lượng cụ thể không còn lỗi với video Facebook và clip Twitch; thông báo lỗi rõ hơn (nêu tên nền tảng cần đăng nhập, bài không có video, HTTP 403, DRM, nội dung trả phí).

### Added

- Download videos from Threads (`threads.com` and `threads.net`), without signing in for public posts. A post with several videos downloads all of them and skips the images. "Best available" picks the highest quality the post offers (e.g. 1080p); a specific quality such as 720p works too.
- The Download page shows which platform a pasted link belongs to.
- The About page lists the supported platforms: YouTube, Facebook, Instagram, Threads, TikTok, X (Twitter), Reddit, Vimeo, Dailymotion, SoundCloud, Twitch, Pinterest, Bluesky, LinkedIn and Douyin, plus 1000+ other sites through yt-dlp.
- Clear error messages for a post with no video, a site refusing the download (HTTP 403), a video with no downloadable format, DRM-protected content and paid-only (VIP/Premium) content.

### Changed

- Sign-in errors now name the platform and say what to do, e.g. "Instagram requires signing in to download this content. Sign in to Instagram in your browser, export cookies, then select the cookies file."
- A quality choice now refers to the shorter side of the video, so 720p of a vertical video is 720×1280. The preview lists the available qualities the same way.

### Fixed

- Choosing a specific quality (480p, 720p, 1080p) no longer fails with "Requested format is not available" on sites whose formats have no height information or only one quality, such as Facebook videos and Twitch clips. The app now falls back to the closest available format.
- HTTP 403 and "Requested format is not available" errors no longer always blame the download engine; updating yt-dlp is suggested when its own warnings point to an outdated engine (e.g. YouTube).
- After a failed analysis, the preview no longer keeps showing the previous link.

### Known issues

- Zing MP3 songs currently report "only for VIP accounts", and Bilibili refuses downloads (HTTP 403) from Vietnam. Both are limits on the sites' side; the links can still be tried.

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

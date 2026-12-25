# Changelog

All notable changes to Download (formerly Multimedia Auto Tool) are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow SemVer.

## [Unreleased]

## [1.2.0] - 2026-12-25

> **Chọn đúng video:** nhiều trang chèn quảng cáo cạnh phim, nên dán liên kết vào có thể tải nhầm quảng cáo. Từ bản này, với trang lạ, ứng dụng tìm các video trong trang và trong khung phát, xếp phim chính lên đầu, ghi "Có thể là quảng cáo" ở video đáng ngờ, rồi để bạn chọn. Bản này cũng sửa lỗi nối nhạc `.aac`, lỗi lộ phần đã cắt khi chèn nhạc vào clip, và báo rõ khi chỉ tải được một phần.

### Added

- **Choose the right video**: on a page the app does not know, **Analyze** now looks for the videos in the page and in its embedded players, and lists them with picture, length, resolution and site. The most likely main video comes first and is selected; short clips and videos from advertising servers are marked "May be an ad". Choose up to 20 videos and download them together.
- Videos of exactly the same length are told apart by a small part of their picture and sound. Episodes cut the same way, episodes with the same ad in the middle, and two dubs that share one picture now show as separate videos.
- If you click **Download** without analyzing, the app picks the main video by the same rules. When it cannot tell, it downloads nothing and asks you to choose, instead of saving an ad. This also happens when:
  - the only video left on the page is a short clip (under 3 minutes, or of unknown length) that plays in an embedded player or comes from another site, also after a redirect. A clip from the page's own site, a video of 3 minutes or more, or a link straight to a video file is downloaded as before;
  - the page answers too slowly while the app reads it, and it has two or more items, such as a film and an ad, or a film and a song. A page with only songs, such as a podcast feed, is still downloaded in full;
  - two or more videos have no known length, and no other video is clearly the main one.
- With **Download whole playlist** on, every item is downloaded except videos marked "May be an ad". If such a clip is the only video, the app asks you to choose. When the page could not be read, the app downloads every item and says that some of them may be ads.
- Videos with copy protection (DRM) and live broadcasts are listed with the reason why they cannot be downloaded. The app does not get around copy protection or paywalls.
- While it reads a page, the app does not follow links of that page into your home or office network.
- Downloads stop with a clear message when they use too much memory, instead of slowing down the whole computer.

### Changed

- A download that gets only some of its items is now shown as "Partly done", in its own color, with the numbers: "Downloaded 18 of 20 items". Before, it was shown as done.
- A video with a missing piece is no longer kept as if it were complete.
- Videos found on a page come without subtitles or an embedded thumbnail.

### Fixed

- **Join audio**, **Add music** and **Video + audio** now count the real length of `.aac` files and of `.mp3` files without a length in their header, instead of estimating it: joined songs no longer have silence between them or lose their end, and the length is checked after a join without re-encoding.
- Adding music to a clip, or combining it with a new sound track, no longer brings back the part you had trimmed off its start. This happened when the result was saved as MKV; such clips are now saved as MOV or MP4.
- Files that a page names the same, such as the episodes of a feed, are no longer counted as done when they overwrite each other: the download says how many were saved.
- Two downloads of the same video into the same folder no longer write to the same file at the same time.
- The error text next to **Analyze** is now red and easier to read.

### Known limits

- Players that a page builds with JavaScript are not found.
- A few links that change at every visit cannot be recognized again when the server gives too little information about the video. The app then says that the video is gone.
- In rare cases the app still cannot tell two videos of the same length apart: when it cannot read their content, or when a page has so many episodes of the same length that the app reaches its limit of reads. Then the list can show them as one video, and the download says that the video is no longer on the page.
- A page that tries to can still get an ad past the rules that spot ads, for example with two short clips in one player, a clip that states a false length, a clip on a subdomain of the page's site, or a page that answers differently while the app analyzes it. In the last case the app says that the page could not be scanned. Check the file when you download straight from a site you do not know.
- Not tried on a real PC yet: antivirus software that scans HTTPS, and VPNs that work through a virtual network adapter (TUN). Both worked in a simulation.

## [1.1.1] - 2026-12-23

> Sửa lỗi trang **Ghép**: khi nối nhanh (không nén lại) các tệp từ máy hoặc phần mềm khác nhau, tệp ra có thể mất hình, sai độ dài mà ứng dụng vẫn báo xong. Từ bản này, ứng dụng nhận ra các tệp đó, nén lại cho đúng và nói rõ lý do. Nếu bạn đã nối tệp bằng bản 1.1.0, hãy xem lại kết quả; tệp gốc không bị ảnh hưởng.

### Fixed

- **Join videos** and **Join audio** without re-encoding could give a broken file that was reported as done: missing frames, a picture that stands still or lasts far too long, or decoding errors. It happened with files that look the same but store their timestamps in different units (for example a clip from an iPhone and one from an Android phone, or an MP4 and an MKV) or were encoded with different settings (most of all H.265). It also happened with MP4 clips whose start or end had been cut off without re-encoding: the removed pictures came back at the joint. Such files are now re-encoded, and the page says why. Clips from the same device with the same settings are still joined without re-encoding.
- **Join audio** with "Keep" on FLAC songs made a file that said it was only as long as the first song. FLAC songs are now always written again as FLAC, with the highest sample rate and bit depth of the list (up to 24-bit), and songs with the same sample rate keep every sample; "Automatic" does this for you, so "Keep" is no longer offered for FLAC. Surround sound stays surround when all songs have the same channels and loudness leveling is off.
- **Join videos** with re-encoding moved the sound against the picture when a clip's sound and picture do not start at the same moment (for example a file made with "Audio offset" in Video + audio). The clip now keeps its timing: silence, or the first picture, fills the start.
- **Join videos** with a transition could leave out all clips behind an MKV file whose picture is shorter than its sound.

### Added

- After a join without re-encoding, the app checks the length of the picture and of the sound (not for `.mp3` and `.aac` files, whose length is only an estimate). A file with the wrong length is not kept, and the app tells you how to re-encode the files instead.

## [1.1.0] - 2026-12-22

> Thêm trang **Ghép** với 4 chế độ: chèn nhạc vào video, nối nhiều video, nối nhiều bài nhạc, ghép hình của tệp này với tiếng của tệp kia. Có thanh âm lượng, chọn đoạn nhạc, lặp/cắt/mờ dần nhạc theo độ dài video, cắt đầu/cuối từng clip, hiệu ứng chuyển cảnh và mờ chồng giữa các bài. Khi được, ứng dụng ghép nhanh mà không nén lại; khi phải nén lại thì nói rõ lý do. Tệp gốc không bao giờ bị sửa hay xoá.

### Added

- New **Merge** page, after Convert in the sidebar, with four modes:
  - **Add music**: one video and one song (or a video whose sound you want to use). Mix the music with the video's own sound or replace it, with separate volume sliders (0–200 %; music volume starts at 40 % so speech stays clear). Choose where the song starts (to skip an intro) and when the music comes in. The output length follows the video, the music or the shorter file: music that is too short loops (can be turned off), music that is too long is cut, and the music fades out over the last 2 s by default (fade in and fade out, 1–10 s). The picture is copied as it is; it is only re-encoded when "Follow the music" has to hold the last frame of a shorter video. A limiter keeps loud mixes from clipping.
  - **Join videos**: 2 to 50 clips in the order of the list. Reorder by dragging, with the arrow buttons or with Alt+Up / Alt+Down, and trim the start and end of each clip (From / To). Transitions: Fade, Fade through black or Slide, 0.5–2 s. Clips of different sizes, frame rates and orientations fit one frame size (same as the first clip, largest in the list, 2160p, 1080p or 720p) with black bars where needed; clips without sound get silence, so the sound stays in sync. Output as MP4 H.264, MP4 H.265 or MKV, with the same quality slider and hardware acceleration as Convert.
  - **Join audio**: 2 to 100 songs (or the sound of videos), with per-song trim, a crossfade (1–10 s) or a silence (0–10 s) between songs, and optional loudness leveling. Output as MP3, AAC, FLAC, WAV, ALAC, Opus or OGG Vorbis, up to Hi-Res sample rates and bit depths; "Automatic" picks FLAC when every song is lossless and MP3 320 kbps otherwise.
  - **Video + audio**: the picture of one file with the sound of another, e.g. a video and an audio track downloaded separately. Both are copied without re-encoding, so even a 1 GB file takes seconds. Shift the sound by up to ±10 s (step 0.05 s) to fix lip sync. "Easy to share MP4" saves an MP4 and only re-encodes the sound to AAC when MP4 cannot hold it.
- **Fast path without re-encoding**: when the files match (same formats, no trim, no transition…), the page says "Fast join, no re-encoding" and the files are joined as they are, with no quality loss. Otherwise it says why re-encoding is needed, for example "the frame sizes differ" or "a transition is used".
- The page shows the output length (trims and transitions included), checks every file and option before you start, and explains what to fix, such as a file without a picture, a trim past the end of a file or a clip too short for the transition.
- Merges run in their own queue with progress, speed and time left, and can be cancelled. Merged files are saved next to the first file (or in the Convert output folder) as `<first file> - merged`, and never overwrite anything.
- Source files are never modified or deleted. The result is written to a temporary file and renamed only when the merge succeeds; a cancelled or failed merge removes its unfinished file and temporary files.
- The page remembers its mode and options between sessions; the list of files is not saved.

### Changed

- The quality slider, hardware acceleration and output folder are shared by the Convert and Merge pages.
- Quitting the app or installing an update while merges are running asks first, as it already did for downloads and conversions.

### Known issues

- Re-encoding many high-resolution clips needs a lot of memory, so the app limits the number of clips for large frame sizes and says how many fit: at 2160p, up to 25 clips without transitions or 12 with transitions; 4K clips joined into 1080p, up to 34 without transitions or 25 with transitions. 1080p clips can use the full 50.
- HDR and 10-bit clips become 8-bit SDR when re-encoded, without proper tone mapping, so colors may look washed out. The page warns before you start.
- With "Easy to share MP4", a VP9 picture is copied into the MP4 as it is; such files may not play on iPhone.
- In Add music, when the output is MP4 or WebM (AAC or Opus sound), the sound above about 18 kHz is filtered out so loud mixes never clip after encoding; this is barely audible and the overall level is about 0.3 dB lower. MKV output with FLAC sound is not filtered.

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

# Multimedia Auto Tool

[![Version](https://img.shields.io/badge/version-1.0.0-2563eb)](https://github.com/duxcoded/multimedia-auto-tool/releases/latest)
[![Windows 10/11 x64](https://img.shields.io/badge/Windows-10%20%7C%2011%20x64-0078d4)](#cai-dat)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**[Tiếng Việt](#tieng-viet)** · **[English](#english)**

---

<a id="tieng-viet"></a>

## Tiếng Việt

Multimedia Auto Tool là ứng dụng Windows giúp bạn tải video và nhạc từ YouTube, Facebook, TikTok cùng hơn 1000 trang khác, rồi chuyển sang định dạng bạn cần (kể cả 4K, Lossless, Hi-Res) chỉ với vài cú bấm.

![Trang Tải xuống, giao diện Tối, tiếng Việt](docs/screenshots/download-dark-vi.png)

**Mục lục:** [Tính năng](#tinh-nang) · [Cài đặt](#cai-dat) · [Hướng dẫn nhanh](#huong-dan-nhanh) · [Câu hỏi thường gặp](#cau-hoi-thuong-gap) · [Cho nhà phát triển](#cho-nha-phat-trien) · [Pháp lý & giấy phép](#phap-ly) · [English ↓](#english)

<a id="tinh-nang"></a>

### Tính năng

- **Tải từ hơn 1000 trang** nhờ [yt-dlp](https://github.com/yt-dlp/yt-dlp): YouTube, Facebook (video, Reel, Watch), TikTok, Instagram, X, Vimeo, SoundCloud…
- **Video tới 4K** và **audio chất lượng cao** (MP3 320 kbps, FLAC, WAV…).
- Tải cả playlist, tải phụ đề (vi, en), nhúng ảnh thumbnail, giới hạn tốc độ, dùng file cookies cho nội dung cần đăng nhập.
- **Hàng đợi** tải và chuyển đổi chạy song song, có tiến độ, tốc độ, thời gian còn lại; nút Huỷ, Thử lại, Mở thư mục.
- **Chuyển đổi video**: H.264, H.265, VP9, AV1, GIF, đổi độ phân giải tới 4K, cắt đoạn.
- **Chuyển đổi audio**: MP3, AAC, FLAC Lossless, WAV 16/24/32-bit, ALAC, Opus, OGG; Hi-Res 96/192 kHz.
- **Tăng tốc phần cứng** bằng GPU NVIDIA (NVENC), Intel (Quick Sync) hoặc AMD (AMF), tự dò và tự quay về CPU nếu GPU lỗi.
- **Cập nhật bằng một nút**: cả ứng dụng lẫn engine (yt-dlp, ffmpeg, deno).
- **Giao diện Việt / Anh** đổi ngay không cần khởi động lại; **Sáng / Tối / Tự động** theo Windows.

**Định dạng khi tải xuống**

| Chế độ | Lựa chọn |
|---|---|
| Video | Chất lượng: Tốt nhất có sẵn, 4K 2160p, 1440p, 1080p, 720p, 480p, 360p · Định dạng: MP4, MKV, WebM |
| Âm thanh | MP3 320 kbps, M4A (AAC), FLAC (lossless), WAV (không nén), Opus |

**Preset chuyển đổi video**

| Preset | Ghi chú |
|---|---|
| MP4 H.264 | Tương thích nhất, mở được trên hầu hết thiết bị |
| MP4 H.265 / HEVC | File nhỏ hơn H.264 ở cùng chất lượng |
| MKV | H.264 + AAC trong container MKV |
| WebM VP9 | VP9 + Opus |
| AV1 (SVT) | Nén tốt nhất, mã hoá chậm hơn |
| GIF | Tối đa 15 fps, bảng màu tối ưu |
| Chỉ giữ âm thanh | Tách audio ra M4A (AAC) |

Tuỳ chọn video: độ phân giải (Giữ nguyên, 4K 2160p, 1440p, 1080p, 720p, 480p), tốc độ khung hình (Giữ nguyên, 24, 30, 60 fps), chất lượng (Chất lượng cao / Cân bằng / File nhỏ), cắt đoạn (Từ / Đến), tăng tốc phần cứng.

**Preset chuyển đổi audio**

| Preset | Loại | Tần số mẫu | Độ sâu bit |
|---|---|---|---|
| MP3 320 kbps | Nén (lossy) | tới 48 kHz | — |
| AAC / M4A 256 kbps | Nén (lossy) | tới 96 kHz | — |
| FLAC Lossless | Lossless | tới 192 kHz | 16 / 24-bit |
| WAV PCM | Không nén | tới 192 kHz | 16 / 24 / 32-bit |
| ALAC (Apple Lossless) | Lossless | tới 192 kHz | 16 / 24-bit |
| Opus 160 kbps | Nén (lossy) | 48 kHz | — |
| OGG Vorbis | Nén (lossy) | tới 96 kHz | — |

Tần số mẫu chọn được: Giữ nguyên, 44.1, 48, 96, 192 kHz (tuỳ preset, như bảng trên). Nhãn **Lossless** và **Hi-Res** (từ 24-bit và từ 48 kHz trở lên) hiện ngay khi bạn chọn. App cảnh báo khi bạn tăng tần số mẫu từ nguồn lossy, vì việc này chỉ làm file to hơn chứ không thêm chất lượng. Có tuỳ chọn chuẩn hoá âm lượng.

![Trang Chuyển đổi với preset FLAC 24-bit 96 kHz](docs/screenshots/convert-hires-dark-vi.png)

<a id="cai-dat"></a>

### Cài đặt

**Yêu cầu:** Windows 10 hoặc 11, 64-bit. Không cần cài Python hay ffmpeg: mọi thứ đã kèm sẵn.

#### Bản cài đặt (khuyên dùng)

1. Mở trang [Releases](https://github.com/duxcoded/multimedia-auto-tool/releases/latest) và tải `Multimedia-Auto-Tool-Setup-1.0.0.exe`.
2. Chạy file vừa tải. **Không cần quyền admin**: app được cài cho riêng tài khoản của bạn vào `%LOCALAPPDATA%\Programs\Multimedia Auto Tool`. Trình cài đặt có tiếng Việt và cho chọn tạo shortcut ngoài Desktop.
3. Nếu Windows hiện **"Windows protected your PC"** (Windows đã bảo vệ PC của bạn): bấm **More info** (Thông tin thêm) → **Run anyway** (Vẫn chạy).

> **Vì sao có cảnh báo SmartScreen?** Bản 1.0.0 chưa được ký số (code signing), nên Windows chưa "nhận ra" nhà phát hành. Phần mềm diệt virus cũng có thể quét lâu hơn bình thường ở lần chạy đầu. Nếu muốn chắc file không bị sửa, so mã SHA-256 với file `.sha256` đi kèm trên trang Releases:
>
> ```powershell
> Get-FileHash .\Multimedia-Auto-Tool-Setup-1.0.0.exe -Algorithm SHA256
> ```

#### Bản portable (không cần cài)

1. Tải `Multimedia-Auto-Tool-1.0.0-portable.zip` từ [Releases](https://github.com/duxcoded/multimedia-auto-tool/releases/latest).
2. Giải nén ra bất kỳ đâu, mở thư mục `Multimedia Auto Tool` và chạy `MultimediaAutoTool.exe`.

Engine đã nằm sẵn trong thư mục `engines\` cạnh file exe. Lưu ý: cài đặt, log và engine bạn cập nhật sau này vẫn được lưu trong hồ sơ người dùng Windows (xem [Dữ liệu và log nằm ở đâu?](#du-lieu-log)).

<a id="huong-dan-nhanh"></a>

### Hướng dẫn nhanh

#### Tải video

1. Mở trang **Tải xuống**, dán một hoặc nhiều link vào ô **Link** (mỗi dòng một link), hoặc bấm **Dán**.
2. (Không bắt buộc) Bấm **Phân tích** để xem trước tiêu đề, kênh, thời lượng và các chất lượng có sẵn.
3. Ở **Tuỳ chọn**, chọn **Video**, chọn **Chất lượng** (vd. 1080p hoặc 4K 2160p) và **Định dạng** (MP4, MKV, WebM).
4. Bấm **Tải xuống**. Theo dõi tiến độ trong **Hàng đợi**; xong thì bấm biểu tượng thư mục để mở file.

File được lưu mặc định vào `Videos\Multimedia Auto Tool`. Đổi bằng nút **Đổi...** cạnh ô **Lưu vào**, hoặc trong **Cài đặt**.

#### Tải audio

Làm như trên nhưng chọn **Âm thanh**, rồi chọn định dạng: **MP3 320 kbps**, **M4A (AAC)**, **FLAC (lossless)**, **WAV (không nén)** hoặc **Opus**.

#### Reel Facebook, nhóm kín và nội dung cần đăng nhập

Một số nội dung chỉ xem được khi đã đăng nhập (Reel trong nhóm kín, video giới hạn độ tuổi, video dành cho hội viên). App không đăng nhập thay bạn mà dùng **file cookies** xuất từ trình duyệt:

1. Cài tiện ích **"Get cookies.txt LOCALLY"** cho Chrome, Edge hoặc Firefox.
2. Đăng nhập trang đó (vd. Facebook) trên trình duyệt và mở đúng trang chứa video.
3. Bấm biểu tượng tiện ích → **Export** để lưu file `cookies.txt` (định dạng Netscape) **chỉ cho trang đang mở**.
4. Trong app, ở dòng **File cookies** bấm **Chọn...** và chọn file vừa lưu, rồi bấm **Tải xuống**.

> **Cảnh báo: không chia sẻ file cookies với bất kỳ ai.** File này hoạt động như chìa khoá đăng nhập: ai có nó có thể vào tài khoản của bạn. Không đính kèm vào issue, tin nhắn hay đưa lên mạng; xoá file khi không cần nữa. Nếu tải lại bị báo cần đăng nhập, cookies có thể đã hết hạn: hãy xuất lại.

#### Chuyển đổi

1. Mở trang **Chuyển đổi**, kéo thả file hoặc thư mục vào khung, hoặc bấm **Thêm file** / **Thêm thư mục** (thư mục được quét cả thư mục con).
2. Ở **Đầu ra**, chọn tab **Video** hoặc **Âm thanh**, rồi chọn **Preset** và các tuỳ chọn (độ phân giải, tần số mẫu, độ sâu bit…).
3. Bấm **Chuyển đổi**. Mặc định file mới nằm cùng thư mục với file gốc và không bao giờ ghi đè: nếu trùng tên, app tự thêm ` (1)`, ` (2)`.

#### Cập nhật

- **Ứng dụng**: vào **Giới thiệu** → **Kiểm tra cập nhật**. Nếu có bản mới, app hiện mục **Có gì mới**; bấm **Tải & cài** để tải, kiểm tra và cài, sau đó app tự mở lại.
- **Engine** (yt-dlp, ffmpeg, deno): cũng ở trang **Giới thiệu**, bấm **Kiểm tra engine** rồi **Cập nhật tất cả engine**. Hãy hoàn tất hoặc huỷ các tác vụ đang chạy trước khi cập nhật engine.
- App tự kiểm tra cập nhật khi khởi động (tắt trong **Cài đặt** → **Kiểm tra cập nhật khi khởi động**). Có bản mới thì mục **Giới thiệu** ở thanh bên hiện chấm đỏ.

#### Ngôn ngữ và giao diện

Vào **Cài đặt**: **Ngôn ngữ** (Theo Windows / Tiếng Việt / English) và **Giao diện** (Sáng / Tối / Tự động theo Windows). Thay đổi áp dụng ngay.

<a id="cau-hoi-thuong-gap"></a>

### Câu hỏi thường gặp

**Tải bị lỗi, hoặc app báo "Engine tải có thể đã cũ"?**
Các trang như YouTube thay đổi thường xuyên. Việc đầu tiên nên làm: **Giới thiệu** → **Kiểm tra engine** → **Cập nhật tất cả engine**, rồi bấm **Thử lại** trên tác vụ lỗi. Nếu vẫn lỗi, bấm **Xem chi tiết** → **Sao chép log** và gửi kèm khi [báo lỗi](https://github.com/duxcoded/multimedia-auto-tool/issues) (nhớ xoá thông tin cá nhân nếu có).

**Video tải về không mở được trên máy cũ / TV / điện thoại?**
Chất lượng "Tốt nhất có sẵn" của YouTube thường là codec **VP9 hoặc AV1** (kể cả khi file có đuôi `.mp4`). Một số trình phát cũ không đọc được. Cách sửa: mở trang **Chuyển đổi**, thêm file, chọn preset **MP4 H.264 (tương thích nhất)** rồi bấm **Chuyển đổi**.

**App báo nội dung cần đăng nhập, video riêng tư hoặc bị chặn theo khu vực?**
Nội dung cần đăng nhập: dùng [file cookies](#huong-dan-nhanh). Video riêng tư hoặc bị chặn khu vực: app không vượt được các giới hạn này.

<a id="du-lieu-log"></a>

**Dữ liệu và log nằm ở đâu?**

| Thư mục | Nội dung |
|---|---|
| `%USERPROFILE%\Videos\Multimedia Auto Tool` | File tải về (mặc định, đổi được trong **Cài đặt**) |
| Cùng thư mục với file gốc | File chuyển đổi (mặc định, đổi được trong **Cài đặt**) |
| `%APPDATA%\MultimediaAutoTool\settings.json` | Cài đặt (**Cài đặt** → **Mở thư mục cài đặt**) |
| `%LOCALAPPDATA%\MultimediaAutoTool\logs\` | Log `app.log`, tối đa 5 file × 2 MB (**Giới thiệu** → **Mở thư mục log**) |
| `%LOCALAPPDATA%\MultimediaAutoTool\bin\` | Engine yt-dlp, ffmpeg, ffprobe, deno (**Cài đặt** → **Mở thư mục engine**) |
| `%LOCALAPPDATA%\Programs\Multimedia Auto Tool\` | Chương trình (bản cài đặt) |

**Gỡ cài đặt thế nào?**
Đóng app, rồi vào **Settings → Apps → Installed apps** (Windows 11) hoặc **Apps & features** (Windows 10), chọn **Multimedia Auto Tool** → **Uninstall**. Trình gỡ sẽ hỏi có xoá luôn cài đặt, log và engine đã tải không (mặc định **Không**). File video, âm thanh bạn đã tải hoặc chuyển đổi **không bao giờ bị xoá**.
Với bản portable: xoá thư mục đã giải nén; muốn sạch hoàn toàn thì xoá thêm `%LOCALAPPDATA%\MultimediaAutoTool` và `%APPDATA%\MultimediaAutoTool`.

**Tăng tốc phần cứng không được dùng?**
App thử mã hoá một khung hình trên GPU trước khi dùng; nếu GPU hoặc driver không hỗ trợ preset đang chọn, app dùng CPU. Sau khi cập nhật driver, vào **Cài đặt** → **Dò lại phần cứng**.

<a id="cho-nha-phat-trien"></a>

### Cho nhà phát triển

**Yêu cầu:** Windows 10/11 x64, **Python 3.13** (PySide6 6.12 chưa có wheel cho 3.14), Git. Để build installer cần thêm [Inno Setup 6](https://jrsoftware.org/isinfo.php) (`winget install JRSoftware.InnoSetup`).

#### Chạy từ source

```powershell
git clone https://github.com/duxcoded/multimedia-auto-tool.git
cd multimedia-auto-tool
py -3.13 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python scripts\fetch_engines.py   # tải yt-dlp, ffmpeg, ffprobe, deno vào build\engines\
python -m mat
```

Khi chạy từ source, app tìm engine ở `%LOCALAPPDATA%\MultimediaAutoTool\bin\` trước, rồi tới `build\engines\`. Phiên bản đọc từ file `VERSION` và `RELEASE_DATE`; không ghi cứng ở nơi khác.

#### Chạy test

```powershell
python -m pytest -q
```

Test cần engine sẽ tự bỏ qua nếu chưa chạy `fetch_engines.py`. `python scripts\smoke_core.py` chạy thử tải và chuyển đổi thật (cần mạng và engine).

#### Build

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1 -FetchEngines -RunTests
```

Kết quả trong `dist\`: `Multimedia-Auto-Tool-Setup-<ver>.exe`, `Multimedia-Auto-Tool-<ver>-portable.zip` và hai file `.sha256`. Tham số khác: `-Python <exe>`, `-ISCC <exe>`, `-WorkRoot <thư mục>` (mặc định `%LOCALAPPDATA%\mat-build`; build chạy trên ổ local rồi mới copy kết quả về `dist\`).

#### Phát hành

1. Sửa `VERSION` (vd. `1.1.0`) và `RELEASE_DATE` (`YYYY-MM-DD`).
2. Trong `CHANGELOG.md`, chuyển nội dung `## [Unreleased]` thành mục `## [1.1.0] - YYYY-MM-DD`. Workflow lấy đúng mục này làm ghi chú Release; thiếu mục thì workflow dừng.
3. Commit, gắn tag và đẩy tag:
   ```powershell
   git tag v1.1.0
   git push origin v1.1.0
   ```
4. GitHub Actions **Release** kiểm tra tag khớp `VERSION`, chạy test, build và tạo Release kèm Setup, bản portable và file `.sha256`.

Release phải là **Latest** (không phải draft hay pre-release) và repo phải public, vì nút cập nhật trong app đọc `releases/latest`.

#### Cấu trúc thư mục

```
src/mat/
  core/          logic không phụ thuộc giao diện: downloader, converter, hwaccel, updater, engines, settings, i18n, theme…
  ui/            PySide6: main_window + các trang Download / Convert / Settings / About, widgets/
  resources/     i18n/en.json, vi.json · styles/*.qss · icons/
tests/           pytest
scripts/         fetch_engines.py, build.ps1, gen_version.py, smoke_core.py…
installer/       mat.spec (PyInstaller), setup.iss (Inno Setup), languages/
.github/workflows/  ci.yml (test mọi push), release.yml (tag v* → Release)
project-specs/, project-docs/   đặc tả và tài liệu kiến trúc
```

<a id="phap-ly"></a>

### Lưu ý pháp lý

Chỉ tải nội dung mà bạn sở hữu hoặc có quyền tải. Hãy tôn trọng bản quyền và điều khoản sử dụng của từng nền tảng (YouTube, Facebook, TikTok…). Bạn tự chịu trách nhiệm về cách mình sử dụng phần mềm này.

### Giấy phép

Multimedia Auto Tool phát hành theo [giấy phép MIT](LICENSE) — © 2026 dunx.

Phần mềm bên thứ ba đi kèm hoặc được sử dụng:

| Thành phần | Giấy phép | Cách sử dụng | Mã nguồn |
|---|---|---|---|
| yt-dlp | Unlicense | `yt-dlp.exe`, chạy như chương trình riêng | [github.com/yt-dlp/yt-dlp](https://github.com/yt-dlp/yt-dlp) |
| FFmpeg (`ffmpeg.exe`, `ffprobe.exe`) | GPL v3 (bản build "win64-gpl") | Chạy như chương trình riêng | [ffmpeg.org](https://ffmpeg.org/download.html) · [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds) |
| Deno | MIT | `deno.exe`, yt-dlp dùng để giải thử thách của YouTube | [github.com/denoland/deno](https://github.com/denoland/deno) |
| Qt / PySide6 | LGPL v3 | Thư viện liên kết động (các DLL trong thư mục `_internal\`) | [code.qt.io/pyside](https://code.qt.io/cgit/pyside/pyside-setup.git/) |

**Về FFmpeg (GPL v3):** Setup.exe và bản portable có kèm nguyên vẹn, không sửa đổi `ffmpeg.exe` và `ffprobe.exe` lấy từ bản build GPL của dự án [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds) (trước đây là BtbN/FFmpeg-Builds). Multimedia Auto Tool chỉ gọi chúng như chương trình riêng, không liên kết vào mã của app, nên mã của app vẫn theo MIT. Theo GPL v3, bạn có quyền nhận mã nguồn tương ứng của các file này:

- Mã nguồn FFmpeg: [ffmpeg.org/download.html](https://ffmpeg.org/download.html) (git: `https://git.ffmpeg.org/ffmpeg.git`). Commit chính xác nằm trong chuỗi phiên bản: chạy `ffmpeg -version`, phần sau chữ `g` trong `N-xxxxx-g<commit>-<ngày>` là mã commit.
- Script build và phiên bản các thư viện đi kèm: [github.com/FFmpeg-Builds/FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds).
- Nếu các nguồn trên không còn cung cấp đúng phiên bản đi kèm một bản phát hành, hãy [mở issue](https://github.com/duxcoded/multimedia-auto-tool/issues) để nhận mã nguồn.

Toàn văn GPL v3: [gnu.org/licenses/gpl-3.0](https://www.gnu.org/licenses/gpl-3.0.html). Các thư viện Python khác (requests, packaging…) theo giấy phép riêng của từng thư viện.

### Tác giả

**dunx** — [github.com/duxcoded](https://github.com/duxcoded)

[↑ Lên đầu](#multimedia-auto-tool) · [English ↓](#english)

---

<a id="english"></a>

## English

Multimedia Auto Tool is a Windows app that downloads video and music from YouTube, Facebook, TikTok and 1000+ other sites, then converts them to the format you need (including 4K, Lossless and Hi-Res) in a few clicks.

![Download page, Light theme, English](docs/screenshots/download-light-en.png)

**Contents:** [Features](#features) · [Installation](#installation) · [Quick guide](#quick-guide) · [FAQ](#faq) · [For developers](#for-developers) · [Legal & license](#legal) · [Tiếng Việt ↑](#tieng-viet)

<a id="features"></a>

### Features

- **Download from 1000+ sites** powered by [yt-dlp](https://github.com/yt-dlp/yt-dlp): YouTube, Facebook (video, Reel, Watch), TikTok, Instagram, X, Vimeo, SoundCloud…
- **Video up to 4K** and **high-quality audio** (MP3 320 kbps, FLAC, WAV…).
- Whole playlists, subtitles (vi, en), embedded thumbnails, speed limit, and a cookies file for content that requires signing in.
- **Queues** for downloads and conversions run in parallel and show progress, speed and time left, with Cancel, Retry and Open folder.
- **Video conversion**: H.264, H.265, VP9, AV1, GIF, resize up to 4K, trim.
- **Audio conversion**: MP3, AAC, FLAC Lossless, WAV 16/24/32-bit, ALAC, Opus, OGG; Hi-Res 96/192 kHz.
- **Hardware acceleration** on NVIDIA (NVENC), Intel (Quick Sync) or AMD (AMF) GPUs, detected automatically, with automatic fallback to the CPU if the GPU encoder fails.
- **One-click updates** for both the app and its engines (yt-dlp, ffmpeg, deno).
- **English / Vietnamese** UI that switches instantly without a restart; **Light / Dark / Auto** theme that follows Windows.

**Download formats**

| Mode | Options |
|---|---|
| Video | Quality: Best available, 4K 2160p, 1440p, 1080p, 720p, 480p, 360p · Container: MP4, MKV, WebM |
| Audio | MP3 320 kbps, M4A (AAC), FLAC (lossless), WAV (uncompressed), Opus |

**Video conversion presets**

| Preset | Notes |
|---|---|
| MP4 H.264 | Most compatible; plays on almost any device |
| MP4 H.265 / HEVC | Smaller than H.264 at the same quality |
| MKV | H.264 + AAC in an MKV container |
| WebM VP9 | VP9 + Opus |
| AV1 (SVT) | Best compression, slower to encode |
| GIF | Up to 15 fps, optimized palette |
| Audio only | Extracts the audio to M4A (AAC) |

Video options: resolution (Keep original, 4K 2160p, 1440p, 1080p, 720p, 480p), frame rate (Keep original, 24, 30, 60 fps), quality (High quality / Balanced / Small file), trim (From / To), hardware acceleration.

**Audio conversion presets**

| Preset | Type | Sample rate | Bit depth |
|---|---|---|---|
| MP3 320 kbps | Lossy | up to 48 kHz | — |
| AAC / M4A 256 kbps | Lossy | up to 96 kHz | — |
| FLAC Lossless | Lossless | up to 192 kHz | 16 / 24-bit |
| WAV PCM | Uncompressed | up to 192 kHz | 16 / 24 / 32-bit |
| ALAC (Apple Lossless) | Lossless | up to 192 kHz | 16 / 24-bit |
| Opus 160 kbps | Lossy | 48 kHz | — |
| OGG Vorbis | Lossy | up to 96 kHz | — |

Available sample rates: Keep original, 44.1, 48, 96, 192 kHz (depending on the preset, as in the table above). **Lossless** and **Hi-Res** (24-bit or more and 48 kHz or more) badges update as you choose. The app warns you when you upsample a lossy source, because that only makes the file bigger without adding quality. Loudness normalization is optional.

![Convert page with the FLAC 24-bit 96 kHz preset](docs/screenshots/convert-hires-light-en.png)

<a id="installation"></a>

### Installation

**Requirements:** Windows 10 or 11, 64-bit. You do not need Python or ffmpeg: everything is bundled.

#### Installer (recommended)

1. Open the [Releases](https://github.com/duxcoded/multimedia-auto-tool/releases/latest) page and download `Multimedia-Auto-Tool-Setup-1.0.0.exe`.
2. Run it. **No admin rights needed**: the app installs for your account only, into `%LOCALAPPDATA%\Programs\Multimedia Auto Tool`. The installer is available in English and Vietnamese and can add a Desktop shortcut.
3. If Windows shows **"Windows protected your PC"**, click **More info** → **Run anyway**.

> **Why the SmartScreen warning?** Version 1.0.0 is not code-signed yet, so Windows does not recognize the publisher. Antivirus software may also take longer than usual to scan it on first run. To make sure the file was not tampered with, compare its SHA-256 with the `.sha256` file on the Releases page:
>
> ```powershell
> Get-FileHash .\Multimedia-Auto-Tool-Setup-1.0.0.exe -Algorithm SHA256
> ```

#### Portable version (no install)

1. Download `Multimedia-Auto-Tool-1.0.0-portable.zip` from [Releases](https://github.com/duxcoded/multimedia-auto-tool/releases/latest).
2. Extract it anywhere, open the `Multimedia Auto Tool` folder and run `MultimediaAutoTool.exe`.

The engines ship in the `engines\` folder next to the exe. Note: settings, logs and any engines you update later are still stored in your Windows user profile (see [Where are my data and logs?](#data-logs)).

<a id="quick-guide"></a>

### Quick guide

#### Download a video

1. Open the **Download** page, paste one or more links into **Links** (one per line), or click **Paste**.
2. (Optional) Click **Analyze** to preview the title, channel, length and available qualities.
3. Under **Options**, pick **Video**, a **Quality** (e.g. 1080p or 4K 2160p) and a **Container** (MP4, MKV, WebM).
4. Click **Download**. Follow the progress in the **Queue**; when it is done, click the folder icon to open the file.

Files are saved to `Videos\Multimedia Auto Tool` by default. Change this with **Change...** next to **Save to**, or in **Settings**.

#### Download audio

Same as above, but pick **Audio** and a format: **MP3 320 kbps**, **M4A (AAC)**, **FLAC (lossless)**, **WAV (uncompressed)** or **Opus**.

#### Facebook Reels, private groups and sign-in-only content

Some content is only visible when you are signed in (Reels in private groups, age-restricted or members-only videos). The app never signs in for you; it uses a **cookies file** exported from your browser instead:

1. Install the **"Get cookies.txt LOCALLY"** extension for Chrome, Edge or Firefox.
2. Sign in to the site (e.g. Facebook) in your browser and open the page with the video.
3. Click the extension icon → **Export** to save a `cookies.txt` file (Netscape format) **for the current site only**.
4. In the app, click **Browse...** on the **Cookies file** row, select that file, then click **Download**.

> **Warning: never share your cookies file.** It works like a login key: anyone who has it can access your account. Do not attach it to issues or messages or upload it anywhere, and delete it when you no longer need it. If downloads start asking for sign-in again, the cookies have probably expired: export them again.

#### Convert

1. Open the **Convert** page, drag and drop files or folders onto it, or click **Add files** / **Add folder** (folders are scanned recursively).
2. Under **Output**, pick the **Video** or **Audio** tab, then a **Preset** and options (resolution, sample rate, bit depth…).
3. Click **Convert**. By default the new file goes next to the original and never overwrites anything: on a name clash the app adds ` (1)`, ` (2)`.

#### Update

- **The app**: go to **About** → **Check for updates**. When a new version exists, the app shows **What's new**; click **Download & install** to download, verify and install it. The app restarts by itself.
- **Engines** (yt-dlp, ffmpeg, deno): also on the **About** page, click **Check engine updates**, then **Update all engines**. Finish or cancel running jobs before updating engines.
- The app checks for updates on start-up (turn this off in **Settings** → **Check for updates on start-up**). When an update is available, **About** in the sidebar shows a red dot.

#### Language and theme

Go to **Settings**: **Language** (Follow Windows / Tiếng Việt / English) and **Theme** (Light / Dark / Auto, following Windows). Changes apply immediately.

<a id="faq"></a>

### FAQ

**A download fails, or the app says "The download engine may be outdated"?**
Sites like YouTube change often. The first thing to try: **About** → **Check engine updates** → **Update all engines**, then click **Retry** on the failed job. If it still fails, click **Show details** → **Copy log** and include it when you [report a bug](https://github.com/duxcoded/multimedia-auto-tool/issues) (remove any personal information first).

**The downloaded video does not play on an older PC, TV or phone?**
YouTube's "Best available" quality is often **VP9 or AV1** (even inside an `.mp4` file), which some older players cannot decode. Fix: open the **Convert** page, add the file, pick the **MP4 H.264 (most compatible)** preset and click **Convert**.

**The app says the content requires sign-in, is private, or is not available in my region?**
Sign-in required: use a [cookies file](#quick-guide). Private or region-blocked videos: the app cannot bypass these restrictions.

<a id="data-logs"></a>

**Where are my data and logs?**

| Folder | Contents |
|---|---|
| `%USERPROFILE%\Videos\Multimedia Auto Tool` | Downloaded files (default; change it in **Settings**) |
| Same folder as the source file | Converted files (default; change it in **Settings**) |
| `%APPDATA%\MultimediaAutoTool\settings.json` | Settings (**Settings** → **Open settings folder**) |
| `%LOCALAPPDATA%\MultimediaAutoTool\logs\` | `app.log`, up to 5 files × 2 MB (**About** → **Open log folder**) |
| `%LOCALAPPDATA%\MultimediaAutoTool\bin\` | yt-dlp, ffmpeg, ffprobe, deno engines (**Settings** → **Open engines folder**) |
| `%LOCALAPPDATA%\Programs\Multimedia Auto Tool\` | The program (installer version) |

**How do I uninstall?**
Close the app, then go to **Settings → Apps → Installed apps** (Windows 11) or **Apps & features** (Windows 10), select **Multimedia Auto Tool** → **Uninstall**. The uninstaller asks whether to also delete your settings, logs and downloaded engines (default **No**). Your downloaded and converted media files are **never deleted**.
Portable version: delete the extracted folder; for a full clean-up also delete `%LOCALAPPDATA%\MultimediaAutoTool` and `%APPDATA%\MultimediaAutoTool`.

**Hardware acceleration is not used?**
The app test-encodes one frame on the GPU before using it; if the GPU or driver does not support the selected preset, it uses the CPU. After updating your graphics driver, go to **Settings** → **Re-detect hardware**.

<a id="for-developers"></a>

### For developers

**Requirements:** Windows 10/11 x64, **Python 3.13** (PySide6 6.12 has no wheel for 3.14 yet), Git. Building the installer also needs [Inno Setup 6](https://jrsoftware.org/isinfo.php) (`winget install JRSoftware.InnoSetup`).

#### Run from source

```powershell
git clone https://github.com/duxcoded/multimedia-auto-tool.git
cd multimedia-auto-tool
py -3.13 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python scripts\fetch_engines.py   # downloads yt-dlp, ffmpeg, ffprobe, deno into build\engines\
python -m mat
```

From source, the app looks for engines in `%LOCALAPPDATA%\MultimediaAutoTool\bin\` first, then in `build\engines\`. The version comes from the `VERSION` and `RELEASE_DATE` files; never hard-code it anywhere else.

#### Run the tests

```powershell
python -m pytest -q
```

Tests that need the engines are skipped until you run `fetch_engines.py`. `python scripts\smoke_core.py` runs real downloads and conversions end to end (needs network access and the engines).

#### Build

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1 -FetchEngines -RunTests
```

Output in `dist\`: `Multimedia-Auto-Tool-Setup-<ver>.exe`, `Multimedia-Auto-Tool-<ver>-portable.zip` and their two `.sha256` files. Other parameters: `-Python <exe>`, `-ISCC <exe>`, `-WorkRoot <dir>` (default `%LOCALAPPDATA%\mat-build`; the build runs on a local drive and only the final files are copied to `dist\`).

#### Release

1. Update `VERSION` (e.g. `1.1.0`) and `RELEASE_DATE` (`YYYY-MM-DD`).
2. In `CHANGELOG.md`, turn the `## [Unreleased]` content into a `## [1.1.0] - YYYY-MM-DD` section. The workflow uses exactly this section as the release notes and fails if it is missing.
3. Commit, tag and push the tag:
   ```powershell
   git tag v1.1.0
   git push origin v1.1.0
   ```
4. The **Release** GitHub Actions workflow checks that the tag matches `VERSION`, runs the tests, builds, and creates the Release with the installer, the portable zip and the `.sha256` files.

The release must be **Latest** (not a draft or pre-release) and the repository must be public, because the in-app updater reads `releases/latest`.

#### Project layout

```
src/mat/
  core/          UI-independent logic: downloader, converter, hwaccel, updater, engines, settings, i18n, theme…
  ui/            PySide6: main_window + Download / Convert / Settings / About pages, widgets/
  resources/     i18n/en.json, vi.json · styles/*.qss · icons/
tests/           pytest
scripts/         fetch_engines.py, build.ps1, gen_version.py, smoke_core.py…
installer/       mat.spec (PyInstaller), setup.iss (Inno Setup), languages/
.github/workflows/  ci.yml (tests on every push), release.yml (tag v* → Release)
project-specs/, project-docs/   specification and architecture docs (Vietnamese)
```

<a id="legal"></a>

### Legal notice

Only download content you own or have permission to download. Respect copyright and the terms of service of each platform (YouTube, Facebook, TikTok…). You are responsible for how you use this software.

### License

Multimedia Auto Tool is released under the [MIT License](LICENSE) — © 2026 dunx.

Bundled or used third-party software:

| Component | License | How it is used | Source |
|---|---|---|---|
| yt-dlp | Unlicense | `yt-dlp.exe`, run as a separate program | [github.com/yt-dlp/yt-dlp](https://github.com/yt-dlp/yt-dlp) |
| FFmpeg (`ffmpeg.exe`, `ffprobe.exe`) | GPL v3 ("win64-gpl" build) | Run as separate programs | [ffmpeg.org](https://ffmpeg.org/download.html) · [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds) |
| Deno | MIT | `deno.exe`, used by yt-dlp to solve YouTube challenges | [github.com/denoland/deno](https://github.com/denoland/deno) |
| Qt / PySide6 | LGPL v3 | Dynamically linked libraries (the DLLs in the `_internal\` folder) | [code.qt.io/pyside](https://code.qt.io/cgit/pyside/pyside-setup.git/) |

**About FFmpeg (GPL v3):** the installer and the portable zip include unmodified `ffmpeg.exe` and `ffprobe.exe` binaries from the GPL build of the [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds) project (formerly BtbN/FFmpeg-Builds). Multimedia Auto Tool only runs them as separate programs and does not link them into its own code, so the app's code stays under MIT. Under the GPL v3 you are entitled to the corresponding source code of these binaries:

- FFmpeg source: [ffmpeg.org/download.html](https://ffmpeg.org/download.html) (git: `https://git.ffmpeg.org/ffmpeg.git`). The exact commit is part of the version string: run `ffmpeg -version`; in `N-xxxxx-g<commit>-<date>`, the part after `g` is the commit hash.
- Build scripts and the versions of the bundled libraries: [github.com/FFmpeg-Builds/FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds).
- If those sources no longer provide the exact version shipped with a release, [open an issue](https://github.com/duxcoded/multimedia-auto-tool/issues) to obtain the source code.

Full GPL v3 text: [gnu.org/licenses/gpl-3.0](https://www.gnu.org/licenses/gpl-3.0.html). Other Python libraries (requests, packaging…) are covered by their own licenses.

### Author

**dunx** — [github.com/duxcoded](https://github.com/duxcoded)

[↑ Back to top](#multimedia-auto-tool) · [Tiếng Việt ↑](#tieng-viet)

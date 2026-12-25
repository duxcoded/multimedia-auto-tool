# Download

Tên cũ / formerly: **Multimedia Auto Tool**

[![Version](https://img.shields.io/badge/version-1.2.0-2563eb)](https://github.com/duxcoded/multimedia-auto-tool/releases/latest)
[![Windows 10/11 x64](https://img.shields.io/badge/Windows-10%20%7C%2011%20x64-0078d4)](#cai-dat)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**[Tiếng Việt](#tieng-viet)** · **[English](#english)**

---

<a id="tieng-viet"></a>

## Tiếng Việt

Download là ứng dụng Windows giúp bạn tải video và nhạc từ YouTube, Facebook, TikTok cùng hơn 1000 trang khác, rồi chuyển sang định dạng bạn cần (kể cả 4K, âm thanh không suy hao, Hi-Res) hoặc ghép video, nhạc lại với nhau, chỉ với vài cú bấm.

![Trang Tải xuống, giao diện Tối, tiếng Việt](docs/screenshots/download-dark-vi.png)

**Mục lục:** [Tính năng](#tinh-nang) · [Nền tảng hỗ trợ](#nen-tang-ho-tro) · [Cài đặt](#cai-dat) · [Hướng dẫn nhanh](#huong-dan-nhanh) · [Câu hỏi thường gặp](#cau-hoi-thuong-gap) · [Cho nhà phát triển](#cho-nha-phat-trien) · [Pháp lý & giấy phép](#phap-ly) · [English ↓](#english)

<a id="tinh-nang"></a>

### Tính năng

- **Tải từ hơn 1000 trang** nhờ [yt-dlp](https://github.com/yt-dlp/yt-dlp): YouTube, Facebook (video, Reel, Watch), TikTok, Instagram, Threads, X (Twitter), Vimeo, SoundCloud… (xem [Nền tảng hỗ trợ](#nen-tang-ho-tro)). Dán liên kết là ứng dụng cho biết liên kết thuộc nền tảng nào.
- **Chọn đúng video**: với trang có quảng cáo chèn cạnh phim, ứng dụng liệt kê các video tìm thấy trong trang, xếp phim chính lên đầu và ghi "Có thể là quảng cáo" ở video đáng ngờ ([cách dùng](#chon-dung-video)).
- **Video tới 4K** và **âm thanh chất lượng cao** (MP3 320 kbps, FLAC, WAV…).
- Tải cả danh sách phát, tải phụ đề (vi, en), nhúng ảnh bìa, giới hạn tốc độ, dùng tệp cookie cho nội dung cần đăng nhập.
- **Hàng đợi** tải và chuyển đổi chạy song song, có tiến độ, tốc độ, thời gian còn lại; nút Huỷ, Thử lại, Mở thư mục.
- **Chuyển đổi video**: H.264, H.265, VP9, AV1, GIF, đổi độ phân giải tới 4K, cắt đoạn.
- **Chuyển đổi âm thanh**: MP3, AAC, FLAC không suy hao, WAV 16/24/32-bit, ALAC, Opus, OGG; Hi-Res 96/192 kHz.
- **Ghép video, nhạc**: chèn nhạc vào video, nối nhiều video hoặc nhiều bài nhạc, ghép hình của tệp này với tiếng của tệp kia. Có thanh âm lượng, chọn đoạn nhạc, cắt đầu/cuối từng clip, hiệu ứng chuyển cảnh; ghép nhanh không nén lại khi các tệp khớp nhau. Tệp gốc không bao giờ bị sửa hay xoá ([hướng dẫn](#ghep)).
- **Tăng tốc phần cứng** bằng GPU NVIDIA (NVENC), Intel (Quick Sync) hoặc AMD (AMF), tự dò và tự quay về CPU nếu GPU lỗi.
- **Cập nhật bằng một nút**: cả ứng dụng lẫn các thành phần xử lý (yt-dlp, ffmpeg, deno).
- **Giao diện Việt / Anh** đổi ngay không cần khởi động lại; **Sáng / Tối / Tự động** theo Windows.

**Định dạng khi tải xuống**

| Chế độ | Lựa chọn |
|---|---|
| Video | Chất lượng: Tốt nhất có sẵn, 4K 2160p, 1440p, 1080p, 720p, 480p, 360p · Định dạng: MP4, MKV, WebM |
| Âm thanh | MP3 320 kbps, M4A (AAC), FLAC (không suy hao), WAV (không nén), Opus |

**Định dạng xuất khi chuyển đổi video**

| Định dạng xuất | Ghi chú |
|---|---|
| MP4 H.264 (tương thích nhất) | Mở được trên hầu hết thiết bị |
| MP4 H.265 / HEVC (nhỏ hơn) | Tệp nhỏ hơn H.264 ở cùng chất lượng |
| MKV | H.264 + AAC trong vỏ MKV |
| WebM VP9 | VP9 + Opus |
| AV1 (SVT) | Nén tốt nhất, mã hoá chậm hơn |
| GIF | Tối đa 15 khung hình/giây, bảng màu tối ưu |
| Chỉ giữ âm thanh | Tách âm thanh ra M4A (AAC) |

Tuỳ chọn video: độ phân giải (Giữ nguyên, 4K 2160p, 1440p, 1080p, 720p, 480p), tốc độ khung hình (Giữ nguyên, 24, 30, 60 fps), chất lượng (Chất lượng cao / Cân bằng / Tệp nhỏ), cắt đoạn (Từ / Đến), tăng tốc phần cứng.

**Định dạng xuất khi chuyển đổi âm thanh**

| Định dạng xuất | Loại | Tần số mẫu | Độ sâu bit |
|---|---|---|---|
| MP3 320 kbps | Nén có suy hao | tới 48 kHz | — |
| AAC / M4A 256 kbps | Nén có suy hao | tới 96 kHz | — |
| FLAC (không suy hao) | Không suy hao | tới 192 kHz | 16 / 24-bit |
| WAV PCM | Không nén | tới 192 kHz | 16 / 24 / 32-bit |
| ALAC (Apple Lossless) | Không suy hao | tới 192 kHz | 16 / 24-bit |
| Opus 160 kbps | Nén có suy hao | 48 kHz | — |
| OGG Vorbis | Nén có suy hao | tới 96 kHz | — |

Tần số mẫu chọn được: Giữ nguyên, 44.1, 48, 96, 192 kHz (tuỳ định dạng xuất, như bảng trên). Nhãn **Không suy hao** và **Hi-Res** (từ 24-bit và từ 48 kHz trở lên) hiện ngay khi bạn chọn. Ứng dụng cảnh báo khi bạn tăng tần số mẫu từ nguồn đã nén có suy hao, vì việc này chỉ làm tệp to hơn chứ không thêm chất lượng. Có tuỳ chọn chuẩn hoá âm lượng.

![Trang Chuyển đổi với định dạng xuất FLAC 24-bit 96 kHz](docs/screenshots/convert-hires-dark-vi.png)

**Các chế độ ghép** (trang **Ghép**)

| Chế độ | Đầu vào → đầu ra | Tuỳ chọn chính |
|---|---|---|
| Chèn nhạc | 1 video + 1 bài nhạc → 1 video | Trộn với tiếng gốc hoặc thay hẳn tiếng gốc · âm lượng tiếng gốc và nhạc 0–200 % · nhạc bắt đầu từ (bỏ đoạn mở đầu), nhạc vào tại · độ dài theo video / theo nhạc / theo tệp ngắn hơn · lặp nhạc · hiện dần, mờ dần 1–10 giây |
| Nối video | 2–50 clip → 1 video | Đổi thứ tự, cắt đầu/cuối từng clip · chuyển cảnh Mờ dần / Mờ qua màu đen / Trượt (0,5–2 giây) · khung hình, tốc độ khung hình · MP4 H.264, MP4 H.265, MKV |
| Nối nhạc | 2–100 bài → 1 tệp âm thanh | Cắt từng bài · nối liền, mờ chồng 1–10 giây hoặc chèn khoảng lặng · cân bằng âm lượng · MP3, AAC, FLAC, WAV, ALAC, Opus, OGG, tới Hi-Res |
| Ghép hình + tiếng | 1 tệp lấy hình + 1 tệp lấy tiếng → 1 video | Chép nguyên, không nén lại · lệch tiếng ±10 giây · MP4 dễ chia sẻ |

Khi các tệp khớp nhau (cùng chuẩn nén, không cắt, không chuyển cảnh…), ứng dụng **nối nhanh, không nén lại**: xong trong vài giây và giữ nguyên chất lượng. Nếu phải nén lại, trang Ghép nói rõ lý do (vd. "khác kích thước khung hình", "có hiệu ứng chuyển cảnh") và dùng chung thanh chất lượng, tăng tốc phần cứng với trang Chuyển đổi. Nhạc chèn vào video không làm nén lại hình, trừ khi phải kéo dài video theo nhạc.

![Trang Ghép, chế độ Nối video với ba clip có cắt đoạn](docs/screenshots/merge-join-video-dark-vi.png)

<a id="nen-tang-ho-tro"></a>

### Nền tảng hỗ trợ

Ứng dụng nhận diện các nền tảng phổ biến dưới đây (danh sách cũng có ở trang **Giới thiệu**). Liên kết từ hơn 1000 trang khác mà yt-dlp hỗ trợ vẫn tải được, chỉ là không hiện tên nền tảng.

YouTube · Facebook · Instagram · Threads · TikTok · X (Twitter) · Reddit · Vimeo · Dailymotion · SoundCloud · Twitch · Pinterest · Bluesky · LinkedIn · Douyin

| Nền tảng | Lưu ý |
|---|---|
| Threads | Liên kết `threads.com` hoặc `threads.net`. Bài công khai tải được không cần đăng nhập. Bài có nhiều video: tải tất cả video, bỏ qua ảnh. |
| Facebook | Nội dung giới hạn (vd. Reel trong nhóm kín) cần [tệp cookie](#tep-cookie). |
| Instagram | Có thể cần [tệp cookie](#tep-cookie). |
| Reddit | Có thể báo cần đăng nhập ("Account authentication is required"): dùng [tệp cookie](#tep-cookie). |
| Vimeo | Liên kết `vimeo.com` yêu cầu đăng nhập: dùng [tệp cookie](#tep-cookie). |
| LinkedIn | Có thể cần [tệp cookie](#tep-cookie). |
| Douyin | Cần [tệp cookie](#tep-cookie) mới xuất từ trình duyệt (không nhất thiết phải đăng nhập). |

**Giới hạn hiện tại:** Zing MP3 báo bài hát "chỉ dành cho tài khoản VIP" và Bilibili từ chối cho tải (HTTP 403) khi tải từ Việt Nam. Đây là giới hạn phía trang web; bạn vẫn có thể dán liên kết để thử.

<a id="cai-dat"></a>

### Cài đặt

**Yêu cầu:** Windows 10 hoặc 11, 64-bit. Không cần cài Python hay ffmpeg: mọi thứ đã kèm sẵn.

#### Bản cài đặt (khuyên dùng)

1. Mở [trang phát hành](https://github.com/duxcoded/multimedia-auto-tool/releases/latest) (Releases) và tải `Multimedia-Auto-Tool-Setup-1.2.0.exe`.
2. Chạy tệp vừa tải. **Không cần quyền quản trị (admin)**: ứng dụng được cài cho riêng tài khoản của bạn vào `%LOCALAPPDATA%\Programs\Multimedia Auto Tool`. Trình cài đặt có tiếng Việt và cho chọn tạo lối tắt ngoài màn hình Desktop.
3. Nếu Windows hiện **"Windows protected your PC"** (Windows đã bảo vệ PC của bạn): bấm **More info** (Thông tin thêm) → **Run anyway** (Vẫn chạy).

Trình cài đặt chép các thành phần xử lý thẳng vào `%LOCALAPPDATA%\MultimediaAutoTool\bin` (chỉ một bản trên máy) và không bao giờ ghi đè bản mới hơn mà bạn đã cập nhật trong ứng dụng.

> **Vì sao có cảnh báo SmartScreen?** Bản 1.2.0 chưa được ký số (code signing), nên Windows chưa "nhận ra" nhà phát hành. Phần mềm diệt virus cũng có thể quét lâu hơn bình thường ở lần chạy đầu. Nếu muốn chắc tệp không bị sửa, so mã SHA-256 với tệp `.sha256` đi kèm trên trang phát hành:
>
> ```powershell
> Get-FileHash .\Multimedia-Auto-Tool-Setup-1.2.0.exe -Algorithm SHA256
> ```

#### Bản portable (không cần cài)

1. Tải `Multimedia-Auto-Tool-1.2.0-portable.zip` từ [trang phát hành](https://github.com/duxcoded/multimedia-auto-tool/releases/latest).
2. Giải nén ra bất kỳ đâu, mở thư mục `Multimedia Auto Tool` và chạy `MultimediaAutoTool.exe`.

Các thành phần xử lý nằm sẵn trong thư mục `engines\` cạnh tệp exe và được dùng tại chỗ. Lưu ý:

- Cài đặt, nhật ký và các thành phần bạn cập nhật sau này vẫn được lưu trong hồ sơ người dùng Windows (xem [Dữ liệu và nhật ký nằm ở đâu?](#du-lieu-log)); bản cập nhật trong `bin\` được ưu tiên hơn bản trong `engines\`.
- Khi có phiên bản ứng dụng mới, nút **Mở trang phát hành** sẽ mở trang tải về: tải tệp zip mới rồi giải nén đè lên thư mục cũ.
- Đừng xoá tệp `portable.txt`: nhờ tệp này ứng dụng biết mình đang chạy ở dạng portable.

<a id="huong-dan-nhanh"></a>

### Hướng dẫn nhanh

#### Tải video

1. Mở trang **Tải xuống**, dán một hoặc nhiều liên kết vào ô **Liên kết** (mỗi dòng một liên kết), hoặc bấm **Dán**. Ứng dụng cho biết liên kết thuộc nền tảng nào (vd. YouTube, Threads).
2. (Không bắt buộc) Bấm **Phân tích** để xem trước tiêu đề, kênh, thời lượng và các chất lượng có sẵn.
3. Ở **Tuỳ chọn**, chọn **Video**, chọn **Chất lượng** (vd. 1080p hoặc 4K 2160p) và **Định dạng** (MP4, MKV, WebM). Nếu video không có đúng chất lượng đã chọn, ứng dụng tải bản gần nhất có sẵn.
4. (Không bắt buộc) Định gửi video qua ứng dụng như WhatsApp? Tick **Dễ chia sẻ (H.264)** (mặc định tắt) để tệp luôn là MP4 với hình H.264 và tiếng AAC. Đổi lại, độ phân giải có thể thấp hơn và có thể mất thêm thời gian chuyển đổi ([chi tiết](#whatsapp-khong-nhan)).
5. Bấm **Tải xuống**. Theo dõi tiến độ trong **Hàng đợi**; xong thì bấm biểu tượng thư mục để mở tệp.

Tệp được lưu mặc định vào `Videos\Multimedia Auto Tool`. Đổi bằng nút **Đổi...** cạnh ô **Lưu vào**, hoặc trong **Cài đặt**.

<a id="chon-dung-video"></a>

#### Chọn đúng video trên trang có quảng cáo

1. Mở đúng trang của phim, sao chép liên kết trên thanh địa chỉ rồi dán vào ứng dụng.
2. Bấm **Phân tích**. Với trang lạ, ứng dụng tìm video trong trang và trong khung phát; có thể mất tới một phút.
3. Xem danh sách: ảnh, thời lượng, độ phân giải, máy chủ. Phim chính thường đứng đầu và được chọn sẵn. Video ngắn hoặc đến từ máy chủ quảng cáo có nhãn **Có thể là quảng cáo**; đây là phỏng đoán, bạn vẫn chọn được.
4. Chọn tối đa 20 video rồi bấm nút tải.

Ứng dụng không tải được video có khoá bản quyền (DRM), video cần trả phí, và phim mà trang chỉ hiện ra sau khi trình duyệt chạy mã của trang. Khi đó, nếu phim có trên YouTube, Vimeo… hãy dán liên kết gốc. Chỉ tải nội dung bạn có quyền tải.

#### Tải âm thanh

Làm như trên nhưng chọn **Âm thanh**, rồi chọn định dạng: **MP3 320 kbps**, **M4A (AAC)**, **FLAC (không suy hao)**, **WAV (không nén)** hoặc **Opus**.

<a id="tep-cookie"></a>

#### Facebook, Instagram, Vimeo, Douyin và nội dung cần đăng nhập

Một số nội dung chỉ xem được khi đã đăng nhập (Reel Facebook trong nhóm kín, video giới hạn độ tuổi, video dành cho hội viên). Instagram và Reddit có thể từ chối khi chưa đăng nhập, Vimeo yêu cầu đăng nhập với liên kết `vimeo.com`, còn Douyin cần cookie mới của trình duyệt. Khi gặp trường hợp này, ứng dụng báo rõ nền tảng nào, ví dụ: "Instagram yêu cầu đăng nhập để tải nội dung này…". Ứng dụng không đăng nhập thay bạn mà dùng **tệp cookie** xuất từ trình duyệt:

1. Cài tiện ích **"Get cookies.txt LOCALLY"** cho Chrome, Edge hoặc Firefox.
2. Đăng nhập trang đó (vd. Facebook, Instagram, Vimeo) trên trình duyệt và mở đúng trang chứa video. Với Douyin, chỉ cần mở trang video trên trình duyệt, không nhất thiết phải đăng nhập.
3. Bấm biểu tượng tiện ích → **Export** để lưu tệp `cookies.txt` (định dạng Netscape) **chỉ cho trang đang mở**.
4. Trong ứng dụng, ở dòng **Tệp cookie** bấm **Chọn...** và chọn tệp vừa lưu, rồi bấm **Tải xuống**.

> **Cảnh báo: không chia sẻ tệp cookie với bất kỳ ai.** Tệp này hoạt động như chìa khoá đăng nhập: ai có nó có thể vào tài khoản của bạn. Không đính kèm vào báo lỗi, tin nhắn hay đưa lên mạng; xoá tệp khi không cần nữa. Nếu tải lại bị báo cần đăng nhập, cookie có thể đã hết hạn: hãy xuất lại.

#### Chuyển đổi

1. Mở trang **Chuyển đổi**, kéo thả tệp hoặc thư mục vào khung, hoặc bấm **Thêm tệp** / **Thêm thư mục** (thư mục được quét cả thư mục con).
2. Ở **Đầu ra**, chọn thẻ **Video** hoặc **Âm thanh**, rồi chọn **Định dạng xuất** và các tuỳ chọn (độ phân giải, tần số mẫu, độ sâu bit…).
3. Bấm **Chuyển đổi**. Mặc định tệp mới nằm cùng thư mục với tệp gốc và không bao giờ ghi đè: nếu trùng tên, ứng dụng tự thêm ` (1)`, ` (2)`.

<a id="ghep"></a>

#### Ghép video, nhạc

1. Mở trang **Ghép** và chọn chế độ ở đầu trang: **Chèn nhạc**, **Nối video**, **Nối nhạc** hoặc **Ghép hình + tiếng**.
2. Thêm tệp: kéo thả vào trang, hoặc bấm **Chọn tệp...** (Chèn nhạc, Ghép hình + tiếng) hay **Thêm tệp** / **Thêm thư mục** (Nối video, Nối nhạc). Ô nhạc và ô lấy tiếng nhận cả tệp video có tiếng.
3. Với **Nối video** và **Nối nhạc**: đổi thứ tự bằng cách kéo các dòng, bấm nút mũi tên hoặc Alt+↑ / Alt+↓; cắt từng tệp bằng ô **Từ** / **Đến** (phút:giây, vd. `1:05.5`; để trống là giữ cả tệp).
4. Chỉnh **Tuỳ chọn** (âm lượng, độ dài đầu ra, chuyển cảnh, định dạng xuất…). Trang hiện **Thời lượng đầu ra**, cho biết sẽ nối nhanh hay phải nén lại, và báo rõ chỗ cần sửa nếu có. Nút **Ghép** chỉ bật khi mọi thứ hợp lệ.
5. Ở **Đầu ra**, chọn thư mục lưu và sửa **Tên tệp** nếu muốn (mặc định `<tên tệp đầu tiên> - merged`), rồi bấm **Ghép**. Theo dõi tiến độ trong **Hàng đợi**.

Mặc định tệp ghép nằm cùng thư mục với tệp đầu tiên và không bao giờ ghi đè (trùng tên thì thêm ` (1)`, ` (2)`). Tệp gốc không bị sửa hay xoá; huỷ giữa chừng thì tệp ghép dở được xoá.

Có hình và tiếng nằm ở hai tệp riêng? Dùng **Ghép hình + tiếng**: cả hai được chép nguyên nên tệp 1 GB cũng chỉ mất vài giây. Nếu tiếng lệch hình, chỉnh **Lệch tiếng** (số dương làm tiếng chậm lại, số âm làm tiếng sớm lên).

#### Cập nhật

- **Ứng dụng**: vào **Giới thiệu** → **Kiểm tra cập nhật**. Nếu có bản mới, ứng dụng hiện mục **Có gì mới**; bấm **Tải về và cài** để tải, kiểm tra và cài, sau đó ứng dụng tự mở lại. Ở bản portable, nút này là **Mở trang phát hành** (xem [Bản portable](#cai-dat)).
- **Thành phần xử lý** (yt-dlp, ffmpeg, deno): cũng ở trang **Giới thiệu**, bấm **Kiểm tra thành phần** rồi **Cập nhật tất cả thành phần**. Hãy hoàn tất hoặc huỷ các tác vụ đang chạy trước khi cập nhật.
- Ứng dụng tự kiểm tra cập nhật khi khởi động (tắt trong **Cài đặt** → **Kiểm tra cập nhật khi khởi động**). Có bản mới thì mục **Giới thiệu** ở thanh bên hiện chấm đỏ.

#### Ngôn ngữ và giao diện

Vào **Cài đặt**: **Ngôn ngữ** (Theo Windows / Tiếng Việt / English) và **Giao diện** (Sáng / Tối / Tự động (theo Windows)). Thay đổi áp dụng ngay.

<a id="cau-hoi-thuong-gap"></a>

### Câu hỏi thường gặp

**Tải bị lỗi, hoặc ứng dụng báo "Công cụ tải (yt-dlp) có thể đã cũ"?**
Các trang như YouTube thay đổi thường xuyên. Việc đầu tiên nên làm: **Giới thiệu** → **Kiểm tra thành phần** → **Cập nhật tất cả thành phần**, rồi bấm **Thử lại** trên tác vụ lỗi. Nếu vẫn lỗi, bấm **Xem chi tiết** → **Sao chép nhật ký** và gửi kèm khi [báo lỗi](https://github.com/duxcoded/multimedia-auto-tool/issues) (nhớ xoá thông tin cá nhân nếu có).

**Video tải về không mở được trên máy cũ / TV / điện thoại?**
Chất lượng "Tốt nhất có sẵn" của YouTube thường dùng chuẩn nén **VP9 hoặc AV1** (kể cả khi tệp có đuôi `.mp4`). Một số trình phát cũ không đọc được. Cách sửa: mở trang **Chuyển đổi**, thêm tệp, chọn định dạng xuất **MP4 H.264 (tương thích nhất)** rồi bấm **Chuyển đổi**.

<a id="whatsapp-khong-nhan"></a>

**WhatsApp không nhận video đã tải?**
Một số trang cung cấp video nén bằng **VP9, AV1 hoặc HEVC**. Tệp vẫn có đuôi `.mp4`, nhưng một số ứng dụng, ví dụ WhatsApp, từ chối. Hãy thử một trong hai cách để có tệp H.264, chuẩn được hỗ trợ rộng rãi hơn:

- **Tải lại**: ở trang **Tải xuống**, chọn **Video**, tick **Dễ chia sẻ (H.264)** rồi tải lại liên kết. Ứng dụng ưu tiên bản H.264 có sẵn trên trang; nếu không có thì tự chuyển đổi sau khi tải. Tên tệp mới có thêm ` (H.264)` nên không trùng với bản đã tải trước đó.
- **Dùng tệp đã tải**: mở trang **Chuyển đổi**, thêm tệp, chọn định dạng xuất **MP4 H.264 (tương thích nhất)** rồi bấm **Chuyển đổi**.

Khi bật **Dễ chia sẻ (H.264)**, độ phân giải có thể thấp hơn "Tốt nhất có sẵn": một bài Threads có bản 1080p VP9 có thể chỉ có bản H.264 720p, còn video 4K trên YouTube thường không có bản H.264. Việc chuyển đổi chạy bằng CPU nên cần thêm thời gian; nếu chuyển đổi lỗi, ứng dụng báo lỗi và giữ lại tệp đã tải.

**Ứng dụng báo nội dung cần đăng nhập, video riêng tư hoặc bị chặn theo khu vực?**
Nội dung cần đăng nhập: dùng [tệp cookie](#tep-cookie). Video riêng tư hoặc bị chặn khu vực: ứng dụng không vượt được các giới hạn này.

**Ghép lúc xong ngay, lúc lại lâu?**
Khi các tệp khớp nhau, ứng dụng chép nguyên dữ liệu nên chỉ mất vài giây. Khi phải nén lại (cắt clip, chuyển cảnh, khác kích thước hoặc tốc độ khung hình, chọn định dạng khác…), thời gian tương tự như chuyển đổi. Trang **Ghép** ghi rõ lý do trước khi bạn bấm **Ghép**.

**Ứng dụng báo "Quá nhiều clip cho khung hình này"?**
Nén lại nhiều clip độ phân giải cao cần nhiều bộ nhớ, nên ứng dụng giới hạn số clip để máy không bị treo: khung 2160p tối đa 25 clip (12 clip nếu có chuyển cảnh); clip 4K nối thành 1080p tối đa 34 clip (25 clip nếu có chuyển cảnh); clip 1080p dùng được đủ 50. Hãy chọn khung hình nhỏ hơn, bỏ chuyển cảnh hoặc chia ra nhiều lần ghép.

**Video HDR sau khi nối bị nhạt màu?**
Khi nén lại, clip HDR hoặc 10-bit được chuyển thành 8-bit SDR mà chưa chuyển đổi màu chuẩn, nên màu có thể nhạt; trang **Ghép** cảnh báo trước khi chạy. Nếu các clip cùng thông số, không cắt và không chuyển cảnh, hãy chọn **Giữ nguyên (không nén lại)** ở **Định dạng xuất**: ứng dụng nối nhanh và giữ nguyên hình gốc.

**Tệp "MP4 dễ chia sẻ" không phát được trên iPhone?**
Ở chế độ **Ghép hình + tiếng**, hình VP9 được chép nguyên vào MP4 và iPhone có thể không phát được. Hãy chuyển tệp đó sang **MP4 H.264 (tương thích nhất)** ở trang **Chuyển đổi**.

<a id="du-lieu-log"></a>

**Dữ liệu và nhật ký nằm ở đâu?**

| Thư mục | Nội dung |
|---|---|
| `%USERPROFILE%\Videos\Multimedia Auto Tool` | Tệp tải về (mặc định, đổi được trong **Cài đặt**) |
| Cùng thư mục với tệp gốc | Tệp chuyển đổi (mặc định, đổi được trong **Cài đặt**) |
| Cùng thư mục với tệp đầu tiên | Tệp ghép (mặc định; dùng chung **Thư mục xuất mặc định** với tệp chuyển đổi) |
| `%APPDATA%\MultimediaAutoTool\settings.json` | Cài đặt (**Cài đặt** → **Mở thư mục cài đặt**) |
| `%LOCALAPPDATA%\MultimediaAutoTool\logs\` | Nhật ký `app.log`, tối đa 5 tệp × 2 MB (**Giới thiệu** → **Mở thư mục nhật ký**) |
| `%LOCALAPPDATA%\MultimediaAutoTool\bin\` | Thành phần xử lý yt-dlp, ffmpeg, ffprobe, deno (**Cài đặt** → **Mở thư mục thành phần**) |
| `%LOCALAPPDATA%\Programs\Multimedia Auto Tool\` | Chương trình (bản cài đặt), kèm thư mục `licenses\` |

**Gỡ cài đặt thế nào?**
Đóng ứng dụng, rồi vào **Settings → Apps → Installed apps** (Windows 11) hoặc **Apps & features** (Windows 10), chọn **Download** → **Uninstall**. Trình gỡ luôn xoá thư mục chương trình, sau đó hỏi có xoá luôn cài đặt, nhật ký và các thành phần đã tải không (mặc định **Không**). Tệp video, âm thanh bạn đã tải, chuyển đổi hoặc ghép **không bao giờ bị xoá**.
Với bản portable: xoá thư mục đã giải nén; muốn sạch hoàn toàn thì xoá thêm `%LOCALAPPDATA%\MultimediaAutoTool` và `%APPDATA%\MultimediaAutoTool`.

**Tăng tốc phần cứng không được dùng?**
Ứng dụng thử mã hoá một khung hình trên GPU trước khi dùng; nếu GPU hoặc driver không hỗ trợ định dạng xuất đang chọn, ứng dụng dùng CPU. Sau khi cập nhật driver, vào **Cài đặt** → **Dò lại phần cứng**.

<a id="cho-nha-phat-trien"></a>

### Cho nhà phát triển

**Yêu cầu:** Windows 10/11 x64, **Python 3.13** (PySide6 6.12 chưa hỗ trợ 3.14), Git. Để đóng gói trình cài đặt cần thêm [Inno Setup 6](https://jrsoftware.org/isinfo.php) (`winget install JRSoftware.InnoSetup`).

#### Chạy từ mã nguồn

```powershell
git clone https://github.com/duxcoded/multimedia-auto-tool.git
cd multimedia-auto-tool
py -3.13 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python scripts\fetch_engines.py   # tải yt-dlp, ffmpeg, ffprobe, deno vào build\engines\
python -m mat
```

Khi chạy từ mã nguồn, ứng dụng tìm thành phần xử lý ở `%LOCALAPPDATA%\MultimediaAutoTool\bin\` trước, rồi tới `build\engines\`. Phiên bản đọc từ tệp `VERSION` và `RELEASE_DATE`; không ghi cứng ở nơi khác.

#### Chạy kiểm thử

```powershell
python -m pytest -q
```

Kiểm thử cần thành phần xử lý sẽ tự bỏ qua nếu chưa chạy `fetch_engines.py`. `python scripts\smoke_core.py` chạy thử tải và chuyển đổi thật (cần mạng và các thành phần).

#### Đóng gói

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1 -FetchEngines -RunTests
```

Kết quả trong `dist\`: `Multimedia-Auto-Tool-Setup-<ver>.exe`, `Multimedia-Auto-Tool-<ver>-portable.zip`, mỗi tệp kèm `.sha256`. Cả hai đều có thư mục `licenses\` cạnh tệp exe. Tham số khác: `-WithFfmpegSource` (tải thêm `ffmpeg-source-<commit>.tar.gz`, mã nguồn FFmpeg đúng bản đóng gói; CI luôn bật), `-Python <exe>`, `-ISCC <exe>`, `-WorkRoot <thư mục>` (mặc định `%LOCALAPPDATA%\mat-build`; việc đóng gói chạy trên ổ cục bộ rồi mới chép kết quả về `dist\`).

#### Phát hành

1. Sửa `VERSION` (vd. `1.2.0`) và `RELEASE_DATE` (`YYYY-MM-DD`).
2. Trong `CHANGELOG.md`, chuyển nội dung `## [Unreleased]` thành mục `## [1.2.0] - YYYY-MM-DD`. Quy trình phát hành lấy đúng mục này làm ghi chú; thiếu mục thì quy trình dừng.
3. Commit, gắn tag và đẩy tag:
   ```powershell
   git tag v1.2.0
   git push origin v1.2.0
   ```
4. GitHub Actions **Release** kiểm tra tag khớp `VERSION`, chạy kiểm thử, đóng gói và tạo bản phát hành kèm Setup, bản portable, `ffmpeg-source-<commit>.tar.gz` và các tệp `.sha256`.

Bản phát hành phải là **Latest** (không phải draft hay pre-release) và repo phải công khai, vì nút cập nhật trong ứng dụng đọc `releases/latest`.

#### Cấu trúc thư mục

```
src/mat/
  core/          logic không phụ thuộc giao diện: downloader, converter, merger, platforms, hwaccel, updater, engines, settings, i18n, theme…
  ui/            PySide6: main_window + các trang Download / Convert / Merge / Settings / About, widgets/
  resources/     i18n/en.json, vi.json · styles/*.qss · icons/ · ytdlp_plugins/ (plugin yt-dlp: Threads)
tests/           pytest
scripts/         fetch_engines.py, fetch_ffmpeg_source.py, gen_notices.py, build.ps1, smoke_core.py…
installer/       mat.spec (PyInstaller), setup.iss (Inno Setup), languages/, licenses/
.github/workflows/  ci.yml (kiểm thử mọi lần push), release.yml (tag v* → bản phát hành)
```

<a id="phap-ly"></a>

### Lưu ý pháp lý

Chỉ tải nội dung mà bạn sở hữu hoặc có quyền tải. Hãy tôn trọng bản quyền và điều khoản sử dụng của từng nền tảng (YouTube, Facebook, TikTok…). Bạn tự chịu trách nhiệm về cách mình sử dụng phần mềm này.

### Giấy phép

Download phát hành theo [giấy phép MIT](LICENSE) — © 2026 dunx.

Phần mềm bên thứ ba đi kèm hoặc được sử dụng:

| Thành phần | Giấy phép | Cách sử dụng | Mã nguồn |
|---|---|---|---|
| yt-dlp | Unlicense | `yt-dlp.exe`, chạy như chương trình riêng | [github.com/yt-dlp/yt-dlp](https://github.com/yt-dlp/yt-dlp) |
| FFmpeg (`ffmpeg.exe`, `ffprobe.exe`) | GPL v3 (bản build "win64-gpl") | Chạy như chương trình riêng | `ffmpeg-source-<commit>.tar.gz` trên trang phát hành · [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds) |
| Deno | MIT | `deno.exe`, yt-dlp dùng để giải thử thách của YouTube | [github.com/denoland/deno](https://github.com/denoland/deno) |
| Qt / PySide6 | LGPL v3 | Thư viện liên kết động (các DLL trong thư mục `_internal\`) | [code.qt.io/pyside](https://code.qt.io/cgit/pyside/pyside-setup.git/) |

Toàn văn các giấy phép (GPL v3, LGPL v3, Unlicense, MIT và giấy phép của các thư viện Python đi kèm) cùng tệp `THIRD-PARTY-NOTICES.md` nằm trong thư mục `licenses\` cạnh tệp exe, ở cả bản cài đặt lẫn bản portable.

**Về FFmpeg (GPL v3):** bản cài đặt và bản portable kèm nguyên vẹn, không sửa đổi `ffmpeg.exe` và `ffprobe.exe` từ bản build GPL của [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds) (trước đây là BtbN/FFmpeg-Builds). Ứng dụng chỉ gọi chúng như chương trình riêng, không liên kết vào mã của mình, nên mã của ứng dụng vẫn theo MIT. Mã nguồn FFmpeg đúng bản đóng gói được đính kèm mỗi bản phát hành dưới tên `ffmpeg-source-<commit>.tar.gz`; script build và phiên bản các thư viện đi kèm có tại [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds).

### Tác giả

**dunx** — [github.com/duxcoded](https://github.com/duxcoded)

[↑ Lên đầu](#download) · [English ↓](#english)

---

<a id="english"></a>

## English

Download is a Windows app that downloads video and music from YouTube, Facebook, TikTok and 1000+ other sites, then converts them to the format you need (including 4K, Lossless and Hi-Res) or merges videos and music together, in a few clicks.

![Downloads page, Light theme, English](docs/screenshots/download-light-en.png)

**Contents:** [Features](#features) · [Supported platforms](#supported-platforms) · [Installation](#installation) · [Quick guide](#quick-guide) · [FAQ](#faq) · [For developers](#for-developers) · [Legal & license](#legal) · [Tiếng Việt ↑](#tieng-viet)

<a id="features"></a>

### Features

- **Download from 1000+ sites** powered by [yt-dlp](https://github.com/yt-dlp/yt-dlp): YouTube, Facebook (video, Reel, Watch), TikTok, Instagram, Threads, X (Twitter), Vimeo, SoundCloud… (see [Supported platforms](#supported-platforms)). Paste a link and the app tells you which platform it belongs to.
- **Choose the right video**: on pages that put ads next to the film, the app lists the videos it finds, puts the main one first and marks the others "May be an ad" when they look like ads ([how to](#choose-video)).
- **Video up to 4K** and **high-quality audio** (MP3 320 kbps, FLAC, WAV…).
- Whole playlists, subtitles (vi, en), embedded thumbnails, speed limit, and a cookies file for content that requires signing in.
- **Queues** for downloads and conversions run in parallel and show progress, speed and time left, with Cancel, Retry and Open folder.
- **Video conversion**: H.264, H.265, VP9, AV1, GIF, resize up to 4K, trim.
- **Audio conversion**: MP3, AAC, FLAC Lossless, WAV 16/24/32-bit, ALAC, Opus, OGG; Hi-Res 96/192 kHz.
- **Merge video and music**: add music to a video, join several videos or songs, or combine the picture of one file with the sound of another. Volume sliders, music start point, per-clip trim and transitions; a fast join without re-encoding when the files match. Source files are never modified or deleted ([how to](#merge)).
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

**Merge modes** (**Merge** page)

| Mode | Input → output | Main options |
|---|---|---|
| Add music | 1 video + 1 song → 1 video | Mix with the video's own sound or replace it · original and music volume 0–200 % · music starts from (skip an intro), music comes in at · length follows the video / the music / the shorter file · loop the music · fade in, fade out 1–10 s |
| Join videos | 2–50 clips → 1 video | Reorder, trim the start/end of each clip · transitions Fade / Fade through black / Slide (0.5–2 s) · frame size, frame rate · MP4 H.264, MP4 H.265, MKV |
| Join audio | 2–100 songs → 1 audio file | Trim each song · join directly, crossfade 1–10 s or add silence · even out the loudness · MP3, AAC, FLAC, WAV, ALAC, Opus, OGG, up to Hi-Res |
| Video + audio | 1 file for the picture + 1 file for the sound → 1 video | Copied as is, no re-encoding · sound offset ±10 s · Easy to share MP4 |

When the files match (same formats, no trim, no transition…), the app does a **fast join without re-encoding**: it takes seconds and keeps the original quality. When re-encoding is needed, the Merge page says why (e.g. "the frame sizes differ", "a transition is used") and uses the same quality slider and hardware acceleration as the Convert page. Adding music to a video does not re-encode the picture, unless the video has to be extended to the length of the music.

![Merge page, Add music mode with volume sliders](docs/screenshots/merge-music-light-en.png)

<a id="supported-platforms"></a>

### Supported platforms

The app recognizes the popular platforms below (the list is also on the **About** page). Links from the 1000+ other sites that yt-dlp supports still download; the app just does not show a platform name for them.

YouTube · Facebook · Instagram · Threads · TikTok · X (Twitter) · Reddit · Vimeo · Dailymotion · SoundCloud · Twitch · Pinterest · Bluesky · LinkedIn · Douyin

| Platform | Notes |
|---|---|
| Threads | `threads.com` or `threads.net` links. Public posts download without signing in. Posts with several videos: all videos are downloaded, images are skipped. |
| Facebook | Restricted content (e.g. Reels in private groups) needs a [cookies file](#cookies-file). |
| Instagram | May need a [cookies file](#cookies-file). |
| Reddit | May answer "Account authentication is required": use a [cookies file](#cookies-file). |
| Vimeo | `vimeo.com` links require signing in: use a [cookies file](#cookies-file). |
| LinkedIn | May need a [cookies file](#cookies-file). |
| Douyin | Needs a fresh [cookies file](#cookies-file) exported from your browser (signing in is not necessarily required). |

**Current limits:** Zing MP3 songs report "only for VIP accounts" and Bilibili refuses downloads (HTTP 403) from Vietnam. These limits are on the sites' side; you can still paste the link and try.

<a id="installation"></a>

### Installation

**Requirements:** Windows 10 or 11, 64-bit. You do not need Python or ffmpeg: everything is bundled.

#### Installer (recommended)

1. Open the [Releases](https://github.com/duxcoded/multimedia-auto-tool/releases/latest) page and download `Multimedia-Auto-Tool-Setup-1.2.0.exe`.
2. Run it. **No admin rights needed**: the app installs for your account only, into `%LOCALAPPDATA%\Programs\Multimedia Auto Tool`. The installer is available in English and Vietnamese and can add a Desktop shortcut.
3. If Windows shows **"Windows protected your PC"**, click **More info** → **Run anyway**.

The installer copies the engines straight into `%LOCALAPPDATA%\MultimediaAutoTool\bin` (a single copy on the machine) and never overwrites a newer engine you already updated from inside the app.

> **Why the SmartScreen warning?** Version 1.2.0 is not code-signed yet, so Windows does not recognize the publisher. Antivirus software may also take longer than usual to scan it on first run. To make sure the file was not tampered with, compare its SHA-256 with the `.sha256` file on the Releases page:
>
> ```powershell
> Get-FileHash .\Multimedia-Auto-Tool-Setup-1.2.0.exe -Algorithm SHA256
> ```

#### Portable version (no install)

1. Download `Multimedia-Auto-Tool-1.2.0-portable.zip` from [Releases](https://github.com/duxcoded/multimedia-auto-tool/releases/latest).
2. Extract it anywhere, open the `Multimedia Auto Tool` folder and run `MultimediaAutoTool.exe`.

The engines ship in the `engines\` folder next to the exe and are used in place. Note:

- Settings, logs and any engines you update later are still stored in your Windows user profile (see [Where are my data and logs?](#data-logs)); updated engines in `bin\` take priority over the ones in `engines\`.
- When a new app version is available, the **Open release page** button opens the download page: download the new zip and extract it over the old folder.
- Do not delete `portable.txt`: it is how the app knows it is running as the portable version.

<a id="quick-guide"></a>

### Quick guide

#### Download a video

1. Open the **Downloads** page, paste one or more links into **Links** (one per line), or click **Paste**. The app shows which platform each link belongs to (e.g. YouTube, Threads).
2. (Optional) Click **Analyze** to preview the title, channel, length and available qualities.
3. Under **Options**, pick **Video**, a **Quality** (e.g. 1080p or 4K 2160p) and a **Container** (MP4, MKV, WebM). If the video does not offer the exact quality you chose, the app downloads the closest one available.
4. (Optional) Planning to send the video through an app such as WhatsApp? Tick **Easy to share (H.264)** (off by default) so the file is always an MP4 with H.264 video and AAC audio. In return, the resolution can be lower and converting may take extra time ([details](#whatsapp-video)).
5. Click **Download**. Follow the progress in the **Queue**; when it is done, click the folder icon to open the file.

Files are saved to `Videos\Multimedia Auto Tool` by default. Change this with **Change...** next to **Save to**, or in **Settings**.

<a id="choose-video"></a>

#### Choose the right video on a page with ads

1. Open the page of the film itself, copy the link from the address bar and paste it into the app.
2. Click **Analyze**. On a page the app does not know, it looks for videos in the page and in its embedded players; this can take up to a minute.
3. Check the list: picture, length, resolution, site. The main video usually comes first and is already selected. Short videos and videos from advertising servers are marked **May be an ad**; this is a guess, and you can still choose them.
4. Choose up to 20 videos, then click the download button.

The app cannot download videos with copy protection (DRM), videos you have to pay for, or films that a page only shows after the browser has run its scripts. If the film is also on YouTube, Vimeo…, paste that link instead. Only download content you have the right to download.

#### Download audio

Same as above, but pick **Audio** and a format: **MP3 320 kbps**, **M4A (AAC)**, **FLAC (lossless)**, **WAV (uncompressed)** or **Opus**.

<a id="cookies-file"></a>

#### Facebook, Instagram, Vimeo, Douyin and sign-in-only content

Some content is only visible when you are signed in (Facebook Reels in private groups, age-restricted or members-only videos). Instagram and Reddit may refuse downloads when you are not signed in, Vimeo requires signing in for `vimeo.com` links, and Douyin needs fresh browser cookies. When this happens, the app names the platform, for example: "Instagram requires signing in to download this content…". The app never signs in for you; it uses a **cookies file** exported from your browser instead:

1. Install the **"Get cookies.txt LOCALLY"** extension for Chrome, Edge or Firefox.
2. Sign in to the site (e.g. Facebook, Instagram, Vimeo) in your browser and open the page with the video. For Douyin, just open the video page in your browser; signing in is not necessarily required.
3. Click the extension icon → **Export** to save a `cookies.txt` file (Netscape format) **for the current site only**.
4. In the app, click **Browse...** on the **Cookies file** row, select that file, then click **Download**.

> **Warning: never share your cookies file.** It works like a login key: anyone who has it can access your account. Do not attach it to issues or messages or upload it anywhere, and delete it when you no longer need it. If downloads start asking for sign-in again, the cookies have probably expired: export them again.

#### Convert

1. Open the **Convert** page, drag and drop files or folders onto it, or click **Add files** / **Add folder** (folders are scanned recursively).
2. Under **Output**, pick the **Video** or **Audio** tab, then a **Preset** and options (resolution, sample rate, bit depth…).
3. Click **Convert**. By default the new file goes next to the original and never overwrites anything: on a name clash the app adds ` (1)`, ` (2)`.

<a id="merge"></a>

#### Merge video and music

1. Open the **Merge** page and pick a mode at the top: **Add music**, **Join videos**, **Join audio** or **Video + audio**.
2. Add files: drag and drop them onto the page, or click **Choose file...** (Add music, Video + audio) or **Add files** / **Add folder** (Join videos, Join audio). The music and sound slots also accept a video file with sound.
3. In **Join videos** and **Join audio**: reorder by dragging rows, with the arrow buttons or with Alt+Up / Alt+Down; trim each file with **From** / **To** (m:ss.s, e.g. `1:05.5`; leave empty to keep the whole file).
4. Adjust the **Options** (volume, output length, transition, output format…). The page shows the **Output length**, tells you whether it will do a fast join or re-encode, and points out anything to fix. **Merge** is enabled only when everything is valid.
5. Under **Output**, pick the folder and edit the **File name** if you like (default `<first file name> - merged`), then click **Merge**. Follow the progress in the **Queue**.

By default the merged file goes next to the first file and never overwrites anything (on a name clash the app adds ` (1)`, ` (2)`). Source files are never modified or deleted; cancelling removes the unfinished file.

Have the picture and the sound in two separate files? Use **Video + audio**: both are copied as they are, so even a 1 GB file takes only seconds. If the sound is out of sync, adjust **Sound offset** (positive values play the sound later, negative values earlier).

#### Update

- **The app**: go to **About** → **Check for updates**. When a new version exists, the app shows **What's new**; click **Download & install** to download, verify and install it. The app restarts by itself. In the portable version this button is **Open release page** instead (see [Portable version](#installation)).
- **Engines** (yt-dlp, ffmpeg, deno): also on the **About** page, click **Check engine updates**, then **Update all engines**. Finish or cancel running jobs before updating engines.
- The app checks for updates on start-up (turn this off in **Settings** → **Check for updates on start-up**). When an update is available, **About** in the sidebar shows a red dot.

#### Language and theme

Go to **Settings**: **Language** (Follow Windows / Tiếng Việt / English) and **Theme** (Light / Dark / Auto (follow Windows)). Changes apply immediately.

<a id="faq"></a>

### FAQ

**A download fails, or the app says "The download engine may be outdated"?**
Sites like YouTube change often. The first thing to try: **About** → **Check engine updates** → **Update all engines**, then click **Retry** on the failed job. If it still fails, click **Show details** → **Copy log** and include it when you [report a bug](https://github.com/duxcoded/multimedia-auto-tool/issues) (remove any personal information first).

**The downloaded video does not play on an older PC, TV or phone?**
YouTube's "Best available" quality is often **VP9 or AV1** (even inside an `.mp4` file), which some older players cannot decode. Fix: open the **Convert** page, add the file, pick the **MP4 H.264 (most compatible)** preset and click **Convert**.

<a id="whatsapp-video"></a>

**WhatsApp will not accept the downloaded video?**
Some sites serve video compressed with **VP9, AV1 or HEVC**. The file is still named `.mp4`, but some apps, WhatsApp for example, refuse it. Try one of these two ways to get an H.264 file, which is more widely supported:

- **Download it again**: on the **Downloads** page, pick **Video**, tick **Easy to share (H.264)** and download the link again. The app prefers an H.264 version from the site and, when there is none, converts the file after the download. The new file name gets an extra ` (H.264)`, so it does not clash with your earlier download.
- **Use the file you already have**: open the **Convert** page, add the file, pick the **MP4 H.264 (most compatible)** preset and click **Convert**.

With **Easy to share (H.264)** on, the resolution can be lower than "Best available": a Threads post offering 1080p in VP9 may offer only 720p in H.264, and 4K YouTube videos usually have no H.264 version. Converting runs on the CPU, so it takes extra time; if it fails, the app says so and keeps the downloaded file.

**The app says the content requires sign-in, is private, or is not available in my region?**
Sign-in required: use a [cookies file](#cookies-file). Private or region-blocked videos: the app cannot bypass these restrictions.

**Why is a merge sometimes instant and sometimes slow?**
When the files match, the app copies the data as it is, which takes only seconds. When re-encoding is needed (trimmed clips, transitions, different frame sizes or frame rates, a different output format…), it takes about as long as a conversion. The **Merge** page shows the reason before you click **Merge**.

**The app says "Too many clips for this frame size"?**
Re-encoding many high-resolution clips needs a lot of memory, so the app limits the number of clips to keep your PC from freezing: at 2160p, up to 25 clips (12 with transitions); 4K clips joined into 1080p, up to 34 clips (25 with transitions); 1080p clips can use the full 50. Choose a smaller frame size, drop the transitions or merge in several batches.

**HDR video looks washed out after joining?**
When re-encoding, HDR and 10-bit clips become 8-bit SDR without proper color conversion, so colors may look washed out; the **Merge** page warns you before it starts. If the clips have the same settings, are not trimmed and have no transitions, pick **Keep as is (no re-encoding)** as the **Output format**: the app does a fast join and keeps the original picture.

**An "Easy to share MP4" file does not play on iPhone?**
In **Video + audio** mode, a VP9 picture is copied into the MP4 as it is, and iPhone may not play it. Convert that file to **MP4 H.264 (most compatible)** on the **Convert** page.

<a id="data-logs"></a>

**Where are my data and logs?**

| Folder | Contents |
|---|---|
| `%USERPROFILE%\Videos\Multimedia Auto Tool` | Downloaded files (default; change it in **Settings**) |
| Same folder as the source file | Converted files (default; change it in **Settings**) |
| Same folder as the first file | Merged files (default; shares the **Default output folder** with converted files) |
| `%APPDATA%\MultimediaAutoTool\settings.json` | Settings (**Settings** → **Open settings folder**) |
| `%LOCALAPPDATA%\MultimediaAutoTool\logs\` | `app.log`, up to 5 files × 2 MB (**About** → **Open log folder**) |
| `%LOCALAPPDATA%\MultimediaAutoTool\bin\` | yt-dlp, ffmpeg, ffprobe, deno engines (**Settings** → **Open engines folder**) |
| `%LOCALAPPDATA%\Programs\Multimedia Auto Tool\` | The program (installer version), including the `licenses\` folder |

**How do I uninstall?**
Close the app, then go to **Settings → Apps → Installed apps** (Windows 11) or **Apps & features** (Windows 10), select **Download** → **Uninstall**. The uninstaller always removes the program folder, then asks whether to also delete your settings, logs and downloaded engines (default **No**). Your downloaded, converted and merged media files are **never deleted**.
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

Output in `dist\`: `Multimedia-Auto-Tool-Setup-<ver>.exe` and `Multimedia-Auto-Tool-<ver>-portable.zip`, each with a `.sha256` file. Both contain a `licenses\` folder next to the exe. Other parameters: `-WithFfmpegSource` (also downloads `ffmpeg-source-<commit>.tar.gz`, the FFmpeg source code matching the bundled binaries; always on in CI), `-Python <exe>`, `-ISCC <exe>`, `-WorkRoot <dir>` (default `%LOCALAPPDATA%\mat-build`; the build runs on a local drive and only the final files are copied to `dist\`).

#### Release

1. Update `VERSION` (e.g. `1.2.0`) and `RELEASE_DATE` (`YYYY-MM-DD`).
2. In `CHANGELOG.md`, turn the `## [Unreleased]` content into a `## [1.2.0] - YYYY-MM-DD` section. The workflow uses exactly this section as the release notes and fails if it is missing.
3. Commit, tag and push the tag:
   ```powershell
   git tag v1.2.0
   git push origin v1.2.0
   ```
4. The **Release** GitHub Actions workflow checks that the tag matches `VERSION`, runs the tests, builds, and creates the Release with the installer, the portable zip, `ffmpeg-source-<commit>.tar.gz` and the `.sha256` files.

The release must be **Latest** (not a draft or pre-release) and the repository must be public, because the in-app updater reads `releases/latest`.

#### Project layout

```
src/mat/
  core/          UI-independent logic: downloader, converter, merger, platforms, hwaccel, updater, engines, settings, i18n, theme…
  ui/            PySide6: main_window + Download / Convert / Merge / Settings / About pages, widgets/
  resources/     i18n/en.json, vi.json · styles/*.qss · icons/ · ytdlp_plugins/ (yt-dlp plugin: Threads)
tests/           pytest
scripts/         fetch_engines.py, fetch_ffmpeg_source.py, gen_notices.py, build.ps1, smoke_core.py…
installer/       mat.spec (PyInstaller), setup.iss (Inno Setup), languages/, licenses/
.github/workflows/  ci.yml (tests on every push), release.yml (tag v* → Release)
```

<a id="legal"></a>

### Legal notice

Only download content you own or have permission to download. Respect copyright and the terms of service of each platform (YouTube, Facebook, TikTok…). You are responsible for how you use this software.

### License

Download is released under the [MIT License](LICENSE) — © 2026 dunx.

Bundled or used third-party software:

| Component | License | How it is used | Source |
|---|---|---|---|
| yt-dlp | Unlicense | `yt-dlp.exe`, run as a separate program | [github.com/yt-dlp/yt-dlp](https://github.com/yt-dlp/yt-dlp) |
| FFmpeg (`ffmpeg.exe`, `ffprobe.exe`) | GPL v3 ("win64-gpl" build) | Run as separate programs | `ffmpeg-source-<commit>.tar.gz` on the release page · [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds) |
| Deno | MIT | `deno.exe`, used by yt-dlp to solve YouTube challenges | [github.com/denoland/deno](https://github.com/denoland/deno) |
| Qt / PySide6 | LGPL v3 | Dynamically linked libraries (the DLLs in the `_internal\` folder) | [code.qt.io/pyside](https://code.qt.io/cgit/pyside/pyside-setup.git/) |

The full license texts (GPL v3, LGPL v3, Unlicense, MIT and the licenses of the bundled Python libraries) and a `THIRD-PARTY-NOTICES.md` file are in the `licenses\` folder next to the exe, in both the installer and the portable version.

**About FFmpeg (GPL v3):** the installer and the portable zip include unmodified `ffmpeg.exe` and `ffprobe.exe` binaries from the GPL build of [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds) (formerly BtbN/FFmpeg-Builds). The app only runs them as separate programs and does not link them into its own code, so the app's own code stays under MIT. The FFmpeg source code matching the bundled binaries is attached to every release as `ffmpeg-source-<commit>.tar.gz`; the build scripts and the versions of the bundled libraries are available at [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds).

### Author

**dunx** — [github.com/duxcoded](https://github.com/duxcoded)

[↑ Back to top](#download) · [Tiếng Việt ↑](#tieng-viet)

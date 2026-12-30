<img src="icon.png" width="112" alt="Icon Bộ Công Cụ Ảnh">

# Bộ Công Cụ Ảnh

Tool Windows xử lý ảnh hàng loạt bằng cách kéo thả, gồm 3 tab:

| Tab | Làm gì | Nơi lưu mặc định |
|---|---|---|
| **Crop trang phục** | Tự nhận diện người, cắt đầu và chân, hoặc chỉ cắt đầu | `<thư mục gốc> _crop` |
| **Đổi sang JPG** | PNG, WEBP, HEIC, AVIF, BMP, GIF, TIFF, ICO, RAW sang JPG | `<thư mục gốc> _JPG` |
| **Lật ảnh và video** | Lật ngang, lật dọc ảnh và video | `<thư mục gốc> _da lat` |

File gốc không bao giờ bị ghi đè. Mọi thứ được xử lý ngay trên máy; tool chỉ kết nối mạng để hỏi GitHub về phiên bản mới.

## Tải và dùng

1. Tải `BoCongCuAnh.zip` ở [bản mới nhất](https://github.com/cauchunho143/bo-cong-cu-anh/releases/latest).
2. Giải nén, mở `BoCongCuAnh.exe`. Giữ thư mục `_internal` nằm cạnh file .exe.
3. Chọn tab, kéo thả file hoặc thư mục vào rồi bấm nút xanh.

Yêu cầu Windows 10/11 64-bit. Tool không có chữ ký số nên lần đầu Windows có thể hiện cảnh báo SmartScreen. Tab crop dùng GPU (DirectX 12) nếu có, không thì dùng CPU. Một số ảnh AVIF và RAW cần codec của Microsoft Store.

## Cập nhật

Tool tự kiểm tra khi mở, hoặc bấm **Kiểm tra phiên bản mới**. Tải zip mới, tắt tool rồi giải nén đè lên thư mục cũ.

## Phát hành bản mới

Sửa `VERSION` trong `updater.py` và nội dung `RELEASE_NOTES.md`, đưa lên nhánh `main` trong cùng một commit. GitHub Actions tự đóng gói và tạo bản phát hành. Tự đóng gói trên máy: chạy `build.ps1`.

## Giấy phép

Mã nguồn: [GPL-3.0](LICENSE). Model và thư viện đi kèm có giấy phép riêng, trong đó model tách trang phục giới hạn mục đích sử dụng: xem [THIRD_PARTY.md](THIRD_PARTY.md).
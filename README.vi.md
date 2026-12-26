<div align="center">

# Enzy

Web framework nối dây lúc build và bộ truy vấn SQL kiểm chứng tĩnh cho [Rul](https://github.com/rul-lang/rul) — bảng kết nối slab không cấp phát động, vòng lặp pull, một binary gốc duy nhất.

[English](./README.md) · **Tiếng Việt**

[![License: MIT OR Apache-2.0](https://img.shields.io/badge/License-MIT%20OR%20Apache--2.0-blue.svg)](./LICENSE-APACHE)
[![Rul: v1.3.3+](https://img.shields.io/badge/Rul-v1.3.3%2B-success.svg)](https://github.com/rul-lang/rul)

</div>

---

## Bắt đầu nhanh

Yêu cầu đã cài [`rul` v1.3.3+](https://github.com/rul-lang/rul) trong `PATH`:

```bash
git clone https://github.com/creditbird/enzy.git
cd enzy
./scripts/build.sh check
./scripts/build.sh test-core
```

## Tổng quan

**Enzy** mang trải nghiệm khai báo HTTP route, chuỗi middleware, sinh tài liệu OpenAPI 3.1 và ánh xạ SQL có kiểu kiểm tra tĩnh vào **Rul thuần (`.rul` / `.rl`)** mà không cần cấp phát struct trên heap, không vướng lỗi hợp đồng region của callback và không gánh chi phí ORM:

1. **Tầng Runtime Pull không chặn (`<= 5` region cho toàn bộ framework)**:
   - `enzy_wire` (`cap 0x0`): Bộ phân tích HTTP/1.1, giải mã `Transfer-Encoding: chunked`, `Expect: 100-continue`, tách `:param` / query và bộ ghi JSON UTF-8 an toàn.
   - `enzy_reactor` (`cap NET | CLOCK | DIVERGE`): Vòng lặp `epoll` đơn luồng dạng Pull quản lý tối đa `448` kết nối keep-alive và `128` slot request (`126` thường + `2` để dành cho `/health` và `/ready`), kiểm soát luồng ghi `EPOLLOUT` không chặn và tự hãm nhận kết nối khi chạm ngưỡng FD ảo.
   - `enzy_auth` (`cap 0x0`): Đối chiếu Bearer / API-key / HMAC hằng thời gian, kiểm tra quyền RBAC và giới hạn tần suất theo khoá hoặc tenant.
2. **Nối dây lúc Build (`enzy` CLI)**:
   - Quét chú thích `# @route`, `# @auth`, `# @body`, `# @ok` trên các tệp `.rul` nghiệp vụ để tự sinh tệp điều phối phía ứng dụng (`enzy_entry.gen.rul`), bộ kiểm tra dữ liệu trên `json_tape` và tài liệu OpenAPI 3.1 / Scalar UI trước bước `rul link`.
3. **Typed SQL kiểm chứng Offline (kiểu `sqlc`, 0 ORM)**:
   - Đối chiếu `queries.sql` trực tiếp với `schema.sql` ngay lúc build (không cần bật DB thật) và sinh hàm truyền tham số `$1..$N` cho SQLite (`stdlib/sqlite_stmt`) cùng PostgreSQL thuần Rul (`rul-ext/pg`), hỗ trợ chuyển thẳng byte JSON từ DB ra HTTP và chế độ `:columnar` căn lề SIMD AVX2.

## Minh hoạ khai báo

Lập trình viên và AI chỉ viết hàm nghiệp vụ thuần kèm chú thích ngay trên hàm, không cần viết tay vòng lặp socket hay tính offset vùng nhớ:

```text
# @route POST /api/v1/orders
# @auth scope="orders:write" idempotent=true
# @body CreateOrderInput
# @ok 201 OrderCreated
export func orders::create ...
```

*(Lưu ý: Enzy `0.1.0` đang trong giai đoạn phát triển tích cực. Theo dõi tiến độ các hạng mục tại [GitHub Issues](https://github.com/creditbird/enzy/issues)).*

<details>
<summary><strong>Cấu hình nâng cao & Giới hạn kỹ thuật</strong></summary>

- **Ngân sách Region tĩnh**: Mỗi chương trình Rul sau khi liên kết có trần cứng `64` region. Enzy giới hạn toàn bộ phần runtime ở mức `<= 5` region để các ứng dụng lớn còn tối thiểu `59` region cho dữ liệu nghiệp vụ, cơ sở dữ liệu và mật mã.
- **Trần bảng FD ảo**: Tiến trình Rul quản lý bảng `1.024` FD ảo (`3..=1026`). Enzy hỗ trợ tối đa `448` kết nối keep-alive đồng thời với `128` slot request (`126` thường + `2` để dành cho `/health` và `/ready`) trên mỗi tiến trình — kết nối rảnh không giữ slot, vượt mức 100 kết nối rảnh mặc định của Cloudflare Tunnel mà vẫn dư rộng cho kết nối DB và tệp.
- **Cô lập quyền tối thiểu (`CapabilityMask`)**: `enzy_reactor` không ép cờ `CAP_TASK` để các dịch vụ 1 luồng giữ quyền nhỏ nhất `CAP_NET | CAP_CLOCK | CAP_DIVERGE`; các dịch vụ có luồng ghi nền kết nối qua một đầu cắm `eventfd` đánh thức tuỳ chọn.

</details>

## Giấy phép

Phát hành song song theo [Giấy phép MIT](./LICENSE-MIT) hoặc [Giấy phép Apache, Phiên bản 2.0](./LICENSE-APACHE) tuỳ bạn chọn.

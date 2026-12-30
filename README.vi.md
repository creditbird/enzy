<div align="center">

# Enzy

Web framework nối dây lúc build và bộ truy vấn SQL kiểm chứng tĩnh cho [Rul](https://github.com/rul-lang/rul) — reactor slab không cấp phát động (`io_uring` + dự phòng `epoll`), vòng lặp pull, một binary gốc duy nhất.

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
./scripts/build.sh deps          # tải rul stdlib và rul-ext đã ghim vào build/deps
./scripts/build.sh all           # kiểm tra cú pháp, ngân sách region, test-core và CLI E2E
./scripts/build.sh test-sockets  # bộ kiểm thử socket reactor (plain và --optimize)
./scripts/build.sh gates         # bộ 5 cổng chịu tải và độ trễ đuôi
```

Để kiểm thử truy vấn SQL trực tiếp trên SQLite và PostgreSQL 18 (round-trip, nhả khoá và đo độ trễ `:one`), chạy:

```bash
./scripts/test-sql-db.sh sqlite
ENZY_PG_CONTAINER=<pg18-container> ./scripts/test-sql-db.sh sqlite postgres
```

## Tổng quan

**Enzy** mang trải nghiệm khai báo HTTP route, nối middleware xác thực/giới hạn tần suất, sinh tài liệu OpenAPI 3.1.0 + Scalar và ánh xạ SQL có kiểu kiểm tra tĩnh vào **Rul thuần (`.rul` / `.rl`)** mà không cần cấp phát struct trên heap, không vướng lỗi hợp đồng region của callback và không gánh chi phí ORM:

1. **Tầng Runtime Pull không chặn (`5` region cho toàn bộ framework)**:
   - `enzy_wire` (`cap 0x0`, 2 region): Bộ phân tích HTTP/1.1, giải mã `Transfer-Encoding: chunked`, `Expect: 100-continue`, tách `:param` / query và bộ ghi JSON UTF-8 an toàn.
   - `enzy_auth` (`cap 0x0`, 1 region): Đối chiếu API-key / Bearer / HS256 JWT hằng thời gian bằng lệnh phần cứng `SHA-NI` kèm xoá sạch vùng nhớ mật mã `wipe_sha` (`92.55 ns/call`), kiểm tra quyền RBAC, xoay khoá bí mật và giới hạn tần suất cửa sổ trượt theo khoá hoặc tenant.
   - `enzy_reactor` (`cap NET | CLOCK | DIVERGE`, 2 region): Reactor đơn luồng `io_uring` (tự động lùi về `epoll` khi đặt `RUL_IO_URING=0`) với gom lô thích ứng không chờ, quản lý tối đa `448` kết nối keep-alive và `128` slot request (`126` thường + `2` để dành cho `/health` và `/ready`), kiểm soát luồng ghi không chặn, `defer`/`resume`, đầu cắm `eventfd` đánh thức tuỳ chọn và tự hãm nhận kết nối khi chạm ngưỡng FD ảo.
2. **Nối dây lúc Build & OpenAPI (`enzy gen`, `enzy build`)**:
   - Công cụ dòng lệnh Rul thuần thống nhất (`build/enzy`, `11/64` region, `cap 0x138`, 0 FFI).
   - Quét chú thích `# @schema`, `# @route`, `# @auth`, `# @body` cùng các móc vòng đời (`# @init`, `# @idle`, `# @wakeup`, `# @idempotency_begin`, `# @idempotency_end`, `# @audit`) trên các tệp `.rul` nghiệp vụ.
   - Tự sinh tệp điều phối phía ứng dụng (`enzy_entry.gen.rul`), bộ kiểm tra body JSON trên `stdlib/json_tape` (`enzy_schema.gen.rul`, chỉ liên kết khi dùng `@body` hoặc `enzy_schema::*`), đặc tả OpenAPI 3.1.0 (`openapi.json`) và trang tài liệu Scalar HTML (`docs.html`) qua `rul-ext/openapi`, cùng tệp `build.sh` xác định theo thứ tự phụ thuộc tô-pô.
3. **Typed SQL kiểm chứng Offline (`enzy sql`, 0 ORM)**:
   - Đối chiếu `queries.sql` trực tiếp với `schema.sql` lúc build (không cần mở DB) và sinh hàm `db::*` truyền tham số `$1..$N` (`:one`, `:many`, `:exec`) cho SQLite (`stdlib/sqlite_stmt`) và PostgreSQL thuần Rul (`rul-ext/pg`).
   - Dùng `1` region runtime chung (`dbrt.st`) và `0` region cho mỗi module truy vấn được sinh.

## Minh hoạ khai báo

Viết hàm nghiệp vụ và schema thuần kèm chú thích trong `.rul`, không cần viết tay vòng lặp socket hay tính offset vùng nhớ (xem [`examples/orders/orders.rul`](./examples/orders/orders.rul)):

```text
# @schema OrderItem {
#   sku: string "Product SKU"
#   qty: integer
# }
# @schema CreateOrder {
#   customer: string "Customer display name"
#   quantity: integer
#   urgent: boolean?
#   items: array<OrderItem>?
# }

# @route POST /orders
# @auth scheme="api_key" scope="orders.read orders.write" idempotent=true audit=true
# @body CreateOrder
Func orders::create
```

Khai báo câu lệnh SQL chuẩn kiểm chứng offline với `schema.sql` (xem [`examples/sql/queries.sql`](./examples/sql/queries.sql)):

```sql
-- name: GetAuthor :one
SELECT id, name, bio, active FROM authors WHERE id = $1;

-- name: BooksByAuthor :many
SELECT b.id, b.title, b.price, a.name AS author
FROM books AS b
JOIN authors a ON a.id = b.author_id
WHERE a.name = $1
ORDER BY b.id;

-- name: SetAuthorActive :exec
UPDATE authors SET active = $2 WHERE id = $1;
```

## Benchmark hiệu năng (Thế hệ v2.1 (Rul thuần), đối đầu 5 bên trên 1 nhân CPU)

Đo xen kẽ tái lập trên đúng 1 nhân CPU khoá cứng (`Intel Core i7-1195G7`, Linux, SQLite 3.54.1 WAL, xác thực `X-API-Key` SHA-256 hằng thời gian + RBAC + kiểm schema JSON, 5 vòng xoay vòng, `49,94 triệu` request, `0` lỗi trên cả 5 đối tượng; `enzy d1045817` + `rul main 9611a26` với tối ưu thuần Rul trên `enzy_wire`/`enzy_sql_rt_sqlite`/`stdlib/json_tape`, `io_uring` và `--target-cpu=native`; báo cáo đầy đủ tại [`docs/BENCHMARKS.md`](./docs/BENCHMARKS.md)):

| Đối tượng | Kích thước | Khởi động lạnh | Peak `VmHWM` | `GET /health` (`c=64`) | `GET /v1/orders/:id` (`c=64`) | `POST /v1/orders` (`c=64`) |
|---|---:|---:|---:|---:|---:|---:|
| **Enzy Thế hệ v2.1 (Rul thuần)** | **192.3 KiB** | **1.65 ms** (`1.14 ms` đo riêng) | **7.70 MiB** | **183,197 rps** (`p99 0.51 ms`) | **116,362 rps** (`p99 0.75 ms`) | **73,051 rps** (`p99 1.35 ms`) |
| C++ (`uWebSockets` + `libsqlite3`, `-O3`) | 111.1 KiB | 3.98 ms | 19.12 MiB | 206,317 rps (`p99 0.48 ms`) | 123,714 rps (`p99 0.60 ms`) | 73,422 rps (`p99 1.19 ms`) |
| Rust Axum (`tokio current_thread` + `rusqlite`) | 1.29 MiB | 1.57 ms | 13.57 MiB | 143,197 rps (`p99 0.54 ms`) | 91,914 rps (`p99 0.79 ms`) | 54,280 rps (`p99 1.56 ms`) |
| Hono + Bun (`bun:sqlite`) | 77.0 MiB + 6.4 KiB | 21.80 ms | 70.67 MiB | 122,242 rps (`p99 0.75 ms`) | 66,563 rps (`p99 1.36 ms`) | 38,249 rps (`p99 2.47 ms`) |
| Go `net/http` (`mattn/go-sqlite3`, `GOMAXPROCS=1`) | 6.80 MiB | 2.81 ms | 24.17 MiB | 75,202 rps (`p99 1.91 ms`) | 38,896 rps (`p99 2.26 ms`) | 26,823 rps (`p99 3.28 ms`) |

**Tiến hoá 5 thế hệ (trung vị `c=64` trên 1 nhân CPU khoá cứng, `0` lỗi):**

| Thế hệ | Peak `VmHWM` (max) | `GET /health` (`c=64`) | `GET /v1/orders/:id` (`c=64`) | `POST /v1/orders` (`c=64`) | Syscalls/req (`health:c64`) |
|---|---:|---:|---:|---:|---:|
| `v0.1.0` Nền tảng | 108.0 MiB | 117,116 rps | 66,333 rps | 44,608 rps | — |
| Tầng 1+2 | 7.12 MiB | 159,480 rps | 92,821 rps | 61,592 rps | 4.00 |
| Tầng 3 | 7.10 MiB | 162,209 rps | 103,159 rps | 64,671 rps | 2.02 (`0.000` clock) |
| Thế hệ v2 (`io_uring` + `native`) | 7.96 MiB (`0 KiB` huge) | 168,278 rps (đỉnh 254.7k) | 107,610 rps (đỉnh 148.5k) | 67,620 rps (đỉnh 92.5k) | 0.0175 (giảm 115.6×) |
| **Thế hệ v2.1 (Rul thuần)** | **7.70 MiB** (`0 KiB` huge) | **183,197 rps** (đỉnh **281.4k**) | **116,362 rps** (đỉnh **175.7k**) | **73,051 rps** (đỉnh **100.9k**) | **0.0165** (giảm **122.6×**) |

*(Thắng Rust Axum `+4.4%–34.6%` trên toàn bộ `9/9` ô — `+26.6%–34.6%` ở `c=64` — đạt `88.8%–99.5%` hiệu năng C++ `uWebSockets` ở `c=64`, biên dịch `35.13 ms` link+build / `37.29 ms` trọn gói, `0 KiB` `AnonHugePages` dưới `THP=always`, `enzy_auth::check_api_key` `92.55 ns/call` so với OpenSSL `151.7 ns/call`, và `0.0000` syscall `clock_gettime`/req; xem [`docs/BENCHMARKS.md`](./docs/BENCHMARKS.md) để đọc toàn bộ báo cáo 5 thế hệ và bảng đối chiếu `io_uring` vs `epoll`.)*

## Trạng thái v0.1.1 & Tài liệu

Enzy `v0.1.1` đã hoàn thiện tầng runtime HTTP thuần Rul (`enzy_wire`, `enzy_auth`, `enzy_reactor`), bộ lệnh thống nhất `enzy <gen|build|sql>` kèm xuất OpenAPI 3.1.0 / Scalar và bộ sinh SQL có kiểu kiểm chứng offline cho SQLite và PostgreSQL. Các lệnh truy vấn DB ở v0.1 chạy đồng bộ — xem `docs/SQL.md` để cấu hình timeout và giới hạn thời gian trên reactor.

- [Giao diện Runtime (`docs/INTERFACE.md`)](./docs/INTERFACE.md)
- [Tài liệu dòng lệnh CLI (`docs/CLI.md`)](./docs/CLI.md)
- [Tài liệu Typed SQL (`docs/SQL.md`)](./docs/SQL.md)
- [Benchmark 5 bên (`docs/BENCHMARKS.md`)](./docs/BENCHMARKS.md) & [Bộ đo (`benchmarks/`)](./benchmarks/)
- [Ứng dụng HTTP mẫu (`examples/orders/`)](./examples/orders/)
- [Schema & Truy vấn SQL mẫu (`examples/sql/`)](./examples/sql/)
- [Nhật ký thay đổi (`CHANGELOG.md`)](./CHANGELOG.md)

<details>
<summary><strong>Cấu hình nâng cao & Giới hạn kỹ thuật</strong></summary>

- **Ngân sách Region tĩnh**: Mỗi chương trình Rul sau khi liên kết có trần cứng `64` region. Phần runtime HTTP của Enzy dùng `5` region (`enzy_wire` 2, `enzy_auth` 1, `enzy_reactor` 2), chừa tới `59` region cho ứng dụng (hoặc `55` khi `# @body` / `enzy_schema::*` liên kết thêm 4 region `json.*`). `enzy_gen` theo dõi tối đa `63` region khai báo (`0..62`) qua bitmask 63-bit, còn `enzy_build` kiểm soát trần 64 region của Rul. `enzy sql` dùng `1` region runtime chung (`dbrt.st`) và `0` region cho mỗi module truy vấn sinh ra.
- **Trần bảng FD ảo**: Tiến trình Rul quản lý bảng `1.024` FD ảo (`3..=1026`). Enzy hỗ trợ tối đa `448` kết nối keep-alive đồng thời với `128` slot request (`126` thường + `2` để dành cho `/health` và `/ready`) trên mỗi tiến trình — kết nối rảnh không giữ slot, để dư rộng cho kết nối DB và tệp.
- **Cô lập quyền tối thiểu (`CapabilityMask`)**: `enzy_wire`, `enzy_auth` và `enzy_schema.gen.rul` chạy ở `cap 0x0`; `enzy_reactor` không ép cờ `CAP_TASK` để các dịch vụ 1 luồng giữ quyền nhỏ nhất `CAP_NET | CAP_CLOCK | CAP_DIVERGE`, kèm đầu cắm `eventfd` đánh thức tuỳ chọn cho tác vụ nền.

</details>

## Giấy phép

Phát hành song song theo [Giấy phép MIT](./LICENSE-MIT) hoặc [Giấy phép Apache, Phiên bản 2.0](./LICENSE-APACHE) tuỳ bạn chọn.

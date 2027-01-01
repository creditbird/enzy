<div align="center">

# Enzy

Web framework nối dây lúc build và bộ truy vấn SQL kiểm chứng tĩnh cho [Rul](https://github.com/rul-lang/rul) — reactor slab không cấp phát động (`io_uring` + dự phòng `epoll`), vòng lặp pull, một binary gốc duy nhất.

[English](./README.md) · **Tiếng Việt**

[![License: MIT OR Apache-2.0](https://img.shields.io/badge/License-MIT%20OR%20Apache--2.0-blue.svg)](./LICENSE-APACHE)
[![Rul: v1.3.4+](https://img.shields.io/badge/Rul-v1.3.4%2B-success.svg)](https://github.com/rul-lang/rul)

</div>

---

## Bắt đầu nhanh

Yêu cầu đã cài [`rul` v1.3.4+](https://github.com/rul-lang/rul) trong `PATH`:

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
   - `enzy_auth` (`cap 0x0`, 1 region): Đối chiếu API-key / Bearer / HS256 JWT hằng thời gian bằng lệnh phần cứng `SHA-NI` kèm xoá sạch vùng nhớ mật mã `wipe_sha` (`79.65 ns/call`), kiểm tra quyền RBAC, xoay khoá bí mật và giới hạn tần suất cửa sổ trượt theo khoá hoặc tenant.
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

## Benchmark, Tốc độ Compile & An toàn bộ nhớ

### AWS EC2 2-Node (`x86_64` & `ARM64`, ghim 1 vCPU, `c=64`)

Đo cô lập 2 máy riêng trong cùng `Cluster Placement Group` tại `us-east-1a` (Node A chạy server ghim đúng 1 vCPU, Node B bắn tải bằng `loadgen` C epoll qua mạng nội bộ VPC; cùng SQLite WAL, xác thực SHA-256 `X-API-Key` hằng thời gian + RBAC + kiểm schema JSON; 5 vòng xoay vòng, **`159,6 triệu` request, `0` lỗi**; xem báo cáo đầy đủ tại [`docs/BENCHMARKS.md`](./docs/BENCHMARKS.md)).

**AWS `c7i.2xlarge` (`x86_64` Intel Xeon Platinum 8488C, `85,0 triệu` request, `0` lỗi):**

| Stack | `GET /health` | `GET /v1/orders/:id` | `POST /v1/orders` | Tốc độ Compile | Binary | Peak RAM | An toàn bộ nhớ |
|---|---:|---:|---:|---:|---:|---:|---|
| **Enzy `v0.2.0` (Rul)** | **286.2k rps** (`0.30 ms`) | **166.1k rps** (`0.66 ms`) | **101.2k rps** (`1.04 ms`) | **74 ms** | **168 KiB** | **6.28 MiB** | **Chứng minh tĩnh region** (`0` GC, `0` `unsafe` trong Rul; FFI sang `libsqlite3`) |
| C++ (`uWebSockets`, `-O3 -flto`) | 246.6k rps (`0.49 ms`) | 146.3k rps (`0.80 ms`) | 82.5k rps (`1.43 ms`) | 10.22 s† | 358 KiB | 19.25 MiB | Thủ công (`malloc`/`free`, rủi ro UB/UAF) |
| Rust Axum (`tokio current_thread`) | 176.3k rps (`0.45 ms`) | 108.4k rps (`0.81 ms`) | 66.4k rps (`1.82 ms`) | 16.30 s† | 1.26 MiB | 14.90 MiB | Borrow checker + `unsafe` runtime/FFI |
| Hono + Bun (`bun:sqlite`) | 159.7k rps (`0.76 ms`) | 90.0k rps (`1.38 ms`) | 52.7k rps (`2.36 ms`) | 56 ms* | 77.0 MiB* | 65.87 MiB | Tracing GC (runtime JSC) |
| Go `net/http` (`GOMAXPROCS=1`) | 93.3k rps (`1.40 ms`) | 53.9k rps (`1.89 ms`) | 36.3k rps (`2.54 ms`) | 13.06 s† | 6.82 MiB | 23.04 MiB | Tracing GC |

**AWS `c7g.2xlarge` (`ARM64` AWS Graviton3 `Neoverse-V1`, `74,5 triệu` request, `0` lỗi):**

| Stack | `GET /health` | `GET /v1/orders/:id` | `POST /v1/orders` | Tốc độ Compile | Binary | Peak RAM | Cold Start |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Enzy `v0.2.0` (Rul)** | 256.1k rps (`0.46 ms`) | **118.8k rps** (`0.94 ms`) | **60.5k rps** (`1.93 ms`) | **84 ms** | **172 KiB** | **5.91 MiB** | 3.56 ms |
| C++ (`uWebSockets`, `-O3 -flto`) | **264.5k rps** (`0.44 ms`) | 116.3k rps (`1.04 ms`) | 55.4k rps (`2.24 ms`) | 9.61 s† | 322 KiB | 16.84 MiB | 4.54 ms |
| Rust Axum (`tokio current_thread`) | 164.3k rps (`0.45 ms`) | 82.2k rps (`0.84 ms`) | 42.4k rps (`1.60 ms`) | 16.74 s† | 1.19 MiB | 12.51 MiB | **2.69 ms** |
| Go `net/http` (`GOMAXPROCS=1`) | 69.3k rps (`1.97 ms`) | 32.5k rps (`2.73 ms`) | 17.7k rps (`4.50 ms`) | 12.13 s† | 6.25 MiB | 20.61 MiB | 4.10 ms |
| Hono + Bun (`bun:sqlite`) | 61.5k rps (`2.00 ms`) | 28.1k rps (`4.26 ms`) | 16.2k rps (`5.52 ms`) | 55 ms* | 76.9 MiB* | 63.55 MiB | 27.68 ms |

*(Độ trễ trong ngoặc là **`p99`**; đo trên commit `05dd69f0` có mã runtime giống hệt `v0.2.0`. \*`Hono + Bun` chạy JIT với runtime `~77 MiB` + script `6.4 KiB` và thời gian `bun install`. †Trên Node A AWS, Enzy được đo thời gian build riêng lẻ trong khi C++, Go và Rust Axum (gồm cả tải crate) build song song. Bảng đủ `c=1, 16, 64` trên AWS, lưu ý `/health` lặp request và lịch sử 6 thế hệ nằm tại [`docs/BENCHMARKS.md`](./docs/BENCHMARKS.md).)*

### Vì sao vừa Compile siêu nhanh vừa An toàn bộ nhớ

- **Biên dịch ra mã máy dưới 100 ms**: `rul link --optimize && rul build -O --target-cpu native` dựng trọn bộ API server trong **`74 ms`** trên AWS `x86_64` và **`84 ms`** trên AWS `ARM64` (không phụ thuộc LLVM; trên cùng máy lúc dựng môi trường song song, C++ `-flto` mất `9.6–10.2 s`, Go `12.1–13.1 s`, Rust Axum `--release` kèm tải crate `16.3–16.7 s`).
- **An toàn bộ nhớ chứng minh từ lúc biên dịch (0 GC, 0 `unsafe` trong Rul)**: Rul kiểm chứng tĩnh quyền sở hữu region (`5/64` region lõi, `14/64` toàn ứng dụng), biên mảng và cận vòng lặp trước khi sinh mã máy — loại bỏ lỗi use-after-free, tràn bộ đệm, phân mảnh heap và độ trễ dừng GC trong toàn bộ mã HTTP/auth/schema thuần Rul (`Peak RAM` chỉ **`6.28 MiB`** trên `x86_64` và **`5.91 MiB`** trên `ARM64` khi chịu tải `c=64`; bài đo SQLite gọi `libsqlite3.so` qua FFI tương tự C++, Rust và Go).
- **Quyền tối thiểu (`CapabilityMask`)**: `enzy_wire`, `enzy_auth` (tự xóa bí mật sau băm bằng `wipe_sha`) và bộ kiểm schema chạy ở `cap 0x0` (không có quyền truy cập tệp, mạng hay syscall).

## Trạng thái v0.2.0 & Tài liệu

Enzy `v0.2.0` hoàn thiện trọn bộ tầng runtime HTTP thuần Rul thế hệ v3 (`enzy_wire`, `enzy_auth`, `enzy_reactor` hỗ trợ `io_uring` + dự phòng `epoll`), bộ lệnh thống nhất `enzy <gen|build|sql>` kèm kiểm schema lúc biên dịch, OpenAPI 3.1.0 / Scalar và bộ sinh SQL có kiểu kiểm chứng offline cho SQLite và PostgreSQL. Các lệnh truy vấn DB hiện chạy đồng bộ — xem `docs/SQL.md` để cấu hình timeout và giới hạn thời gian trên reactor.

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

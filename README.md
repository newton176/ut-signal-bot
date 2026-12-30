# UT Perps Scanner — GitHub Actions

Versi ini menjalankan satu kali scan pada setiap workflow terjadwal (15 menit), lalu menyimpan `ut_multi_state.json` kembali ke repository agar status sinyal bertahan antar-run.

## 1. Keamanan token Telegram

Token yang pernah tertulis langsung di file sumber harus dianggap sudah terekspos. **Revoke token lama dan buat token baru melalui BotFather.** Jangan masukkan token ke file Python, README, atau commit Git.

## 2. Buat repository GitHub

1. Buat repository baru di GitHub.
2. Unggah seluruh isi folder ini dengan struktur yang sama, termasuk `.github/workflows/scanner.yml`.
3. Pastikan branch default repository adalah branch yang ingin dipakai (umumnya `main`).
4. Pastikan `ut_multi_state.json` ikut terunggah.

## 3. Tambahkan GitHub Secrets

Buka **Settings → Secrets and variables → Actions → New repository secret**. Buat dua secret:

- `TELEGRAM_BOT_TOKEN`: token bot Telegram yang baru dari BotFather.
- `TELEGRAM_CHAT_ID`: chat ID tujuan notifikasi.

Jangan pernah menaruh nilai secret di source code atau workflow.

## 4. Izinkan workflow memperbarui state

Buka **Settings → Actions → General → Workflow permissions** dan pilih **Read and write permissions**, lalu simpan. Workflow perlu izin ini untuk commit `ut_multi_state.json` setelah scan.

## 5. Tes

1. Buka tab **Actions**.
2. Pilih workflow **UT Perps Scanner**.
3. Klik **Run workflow** untuk menjalankan tes manual.
4. Buka run tersebut dan periksa log langkah **Run one scan** serta **Persist scanner state**.
5. Pastikan tidak ada error dan file `ut_multi_state.json` diperbarui bila ada perubahan state.

Setelah itu workflow akan dijalankan sesuai jadwal cron setiap 15 menit. Jadwal GitHub Actions bukan real-time: GitHub dapat memulai scheduled workflow beberapa menit terlambat, terutama saat beban tinggi.

## 6. Catatan penting

- Scanner memakai API publik Hyperliquid dan CoinGecko; tidak memerlukan API key untuk kode saat ini.
- Tidak ada dependency pip pihak ketiga; Python standard library sudah cukup.
- `ut_multi_state.json` sengaja disimpan di repository. Jangan menghapus atau mengabaikannya, karena file ini mencegah alert candle yang sama dikirim berulang.
- Workflow hanya dipicu oleh schedule atau tombol manual, bukan oleh commit state, sehingga commit tidak membuat loop workflow.
- Repository publik membuat source code dapat dilihat siapa pun. Secrets tetap disimpan terpisah oleh GitHub, tetapi jangan pernah mencetaknya ke log.
- Pada repository privat, GitHub Free memiliki kuota menit Actions bulanan terbatas. Pemindaian 15 menit berarti sekitar 2.880 eksekusi per 30 hari; periksa estimasi penggunaan di Settings → Billing sebelum mengandalkannya. Standard runner untuk repository publik tidak menghabiskan kuota menit GitHub Actions.
- Tidak ada jaminan bot mengirim sinyal tepat pada menit candle tutup karena jadwal GitHub Actions dapat terlambat dan job harus mulai serta selesai.

## Perubahan dari file asal

1. `BOT_TOKEN` dan `CHAT_ID` dibaca dari environment variables `TELEGRAM_BOT_TOKEN` dan `TELEGRAM_CHAT_ID`.
2. Mode `--once` dipakai agar satu workflow hanya melakukan satu scan.
3. Algoritma indikator, filter, timeframe, pemilihan pair, dan format pesan tidak diubah.

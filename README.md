# HKR Beverage · Halal certificates

Public page where customers search HKR Beverage Sdn. Bhd. products and download their halal certificates. No login needed.

- `index.html`: the page (search, status, open/download PDF, EN/BM/中文)
- `certs.json`: certificate list (`products`, `skus`, `certNo`, `body`, `issued`, `expiry`, `file`, `notes`) and `updated` date
- `files/`: certificate PDFs, referenced by `file` in `certs.json`

Certificates are entered in the internal Claude portal first, then synced here. Only certificates actually issued by JAKIM or a state religious authority are published.

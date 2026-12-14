# Stock Variation Sources — Odoo 20

Odoo's **Inventory Valuation** report (*Accounting › Review › Inventory Valuation*) splits the gap
between your stock and your books into **Accruals** and **Stock Variation**, but it doesn't show
the documents behind them. This free add-on makes both sections clickable.

[![Stock vs Books: the full cycle (4 min video)](docs/videos/stock-vs-books-full-cycle.jpg)](docs/videos/stock-vs-books-full-cycle.mp4)

▶ **[Watch the 4-minute video](docs/videos/stock-vs-books-full-cycle.mp4)**: a month of transactions, how the gap
builds up and gets lost in two totals, and how the add-on traces each difference back to its document
(English captions: [`stock-vs-books-full-cycle.en.srt`](docs/videos/stock-vs-books-full-cycle.en.srt)).

| Click | You get |
|---|---|
| **Bills to Receive**, **Billed Not Received**, **Invoices to be Issued**, **Invoiced Not Delivered** | The purchase or sales order lines behind the accrual |
| **Stock Variation** (or one account under it) | Every source since the last stock closing, grouped by cause, each opening its document |

- **Ties to the cent:** an *Unexplained* check line compares the causes with the report and stays at 0.00.
- **Only real differences:** a receipt, its bill and its accrual cancel out, so only what really differs is shown.
- **Read-only:** never posts or changes an entry; valuation and accrual logic stay standard Odoo.
- **Works on** Odoo 20 Community, Community + Odoo Mates, and Enterprise (same core report); periodic and perpetual; standard, AVCO and FIFO.
- **English and Arabic.**

Causes include inventory adjustments, scrap, cost revaluation, price / cost differences, received not billed,
delivered not invoiced, billed not received, invoiced not delivered, periodic receipts and deliveries, returns,
landed costs, manufacturing, inter-company / transit, dropship, stock moves without order, manual journal entries,
currency & rounding, and prior-period catch-up. The module page
([`static/description/index.html`](account_stock_variation_sources/static/description/index.html)) explains each
cause and the edge cases.

## Install

1. Put `account_stock_variation_sources` in your addons path.
2. Update the apps list and install **Stock Variation Sources**. It depends only on `stock_account`.
3. Open *Accounting › Review › Inventory Valuation* (on plain Community: `/odoo/stock-valuation-closing`) and click.

## Tests

```bash
./odoo-bin -d <db> --addons-path=<odoo>/addons,<this repo> -i account_stock_variation_sources \
    --test-tags /account_stock_variation_sources --stop-after-init
```

## License and author

LGPL-3. Abdelrahman Ashraf — Senior Odoo techno-functional consultant · [edu-abdelrahman-ashraf.odoo.com](https://edu-abdelrahman-ashraf.odoo.com)

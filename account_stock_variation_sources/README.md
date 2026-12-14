# Stock Variation Sources (Odoo 20)

The Inventory Valuation report (*Accounting › Review › Inventory Valuation*) splits the gap
between stock and books into **Accruals** and **Stock Variation**. This add-on makes both clickable:

- **Accruals**: click Bills to Receive, Billed Not Received, Invoices to be Issued or Invoiced Not
  Delivered to open the order lines behind it.
- **Stock Variation**: click it (or one account under it) to see its sources, grouped by cause.

Works on Odoo 20 Community, Community + Odoo Mates accounting, and Enterprise:
the report is core (`account` + `stock_account`) and the add-on only depends on `stock_account`.
Accrual logic is not modified.

## How it reconciles

For each valuation account, since the last posted stock closing:

```
Stock Variation = Σ valued stock moves of the period (+ valuation recomputation per product)
                − Σ posted journal items of the period on the stock account
                − Σ accruals the report deducts (not posted) and inventory-loss reclassifications
                + difference left at the last closing
```

Each source is tagged with its origin (order line, stock move, journal item). A receipt, its bill
and its accrual share the same origin, so they net out: by default only sources **with impact** show.
An **Unexplained** check line compares the total with the report and should always be 0.

## Causes

Received not billed · Delivered not invoiced · Billed not received · Invoiced not delivered ·
Price / cost difference · Receipts / Deliveries (periodic valuation) · Inventory adjustment · Scrap ·
Cost revaluation · Landed costs · Manufacturing / WIP · Returns · Dropship · Inter-company / transit ·
Stock move without order · Manual journal entry · Currency & rounding · Prior-period catch-up · Unexplained

## Roadmap

1. ✅ Cause engine, Stock Variation and Accruals drill-down (this version)
2. Snapshot on posting a closing + PDF attached + activity to the accounting manager
3. Review flag with comment, create bill / invoice from a source
4. Trend across closings, XLSX export, backfill for past closings

License: LGPL-3. Author: Abdelrahman Ashraf.

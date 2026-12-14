{
    'name': "Stock Variation Sources",
    'summary': "Click the Accruals and Stock Variation lines of the Inventory Valuation report "
               "to see the orders and documents behind them, grouped by cause.",
    'description': """
Makes the Inventory Valuation report (Accounting > Review > Inventory Valuation)
explain itself. Each Accruals line opens the order lines it comes from, and the
Stock Variation line opens its sources, line by line:
receipts not billed, deliveries not invoiced, price differences, inventory
adjustments, scrap, cost revaluations, manual journal entries, returns,
manufacturing, inter-company moves and prior-period items. The sum of the
causes always ties to the variation shown, with an Unexplained check line.

Works on Community, Community with Odoo Mates accounting, and Enterprise.
Read-only: the valuation and accrual logic stay standard Odoo.
""",
    'version': '20.0.1.0.0',
    'category': 'Accounting/Accounting',
    'author': "Abdelrahman Ashraf",
    'website': "https://github.com/AbdoAshrafEngineer/Stock-Variation-Sources",
    'license': 'LGPL-3',
    'depends': ['stock_account'],
    'data': [
        'security/ir.access.csv',
        'views/stock_variation_line_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'account_stock_variation_sources/static/src/**/*',
        ],
        'web.assets_tests': [
            'account_stock_variation_sources/static/tests/tours/**/*',
        ],
    },
    'images': ['static/description/banner.png'],
    'installable': True,
}

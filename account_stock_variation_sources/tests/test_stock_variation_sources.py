from freezegun import freeze_time

from odoo import Command, fields
from odoo.tests import HttpCase, TransactionCase, tagged


class StockVariationSourcesCommon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.stock_location = cls.env['stock.warehouse'].search(
            [('company_id', '=', cls.company.id)], limit=1).lot_stock_id
        cls.supplier_location = cls.env.ref('stock.stock_location_suppliers')
        cls.customer_location = cls.env.ref('stock.stock_location_customers')
        cls.vendor = cls.env['res.partner'].create({'name': 'SVS Vendor'})
        cls.category = cls.env['product.category'].create({'name': 'SVS Category'})
        cls.product = cls.env['product.product'].create({
            'name': 'SVS Widget', 'is_storable': True, 'standard_price': 10.0,
            'categ_id': cls.category.id,
        })

    def _move(self, product, qty, src, dest, price_unit=None, **extra):
        move = self.env['stock.move'].create({
            'product_id': product.id,
            'product_uom_qty': qty,
            'location_id': src.id,
            'location_dest_id': dest.id,
            'price_unit': price_unit if price_unit is not None else product.standard_price,
            **extra,
        })
        move._action_confirm()
        move._action_assign()
        move.quantity = qty
        move.picked = True
        move._action_done()
        return move

    def _receive(self, qty, price_unit=None):
        return self._move(self.product, qty, self.supplier_location, self.stock_location, price_unit)

    def _deliver(self, qty):
        return self._move(self.product, qty, self.stock_location, self.customer_location)

    def _run(self, date=False):
        self.env.invalidate_all()
        return self.env['stock.variation.run']._create_for_report(date=date)

    def _impact_by_cause(self, run):
        result = {}
        for line in run.line_ids.filtered(lambda l: l.has_impact and l.kind != 'check'):
            result[line.cause] = self.company.currency_id.round(result.get(line.cause, 0.0) + line.amount)
        return result

    def assertReconciled(self, run):
        self.assertAlmostEqual(run.unexplained_amount, 0.0, places=2,
                               msg="the sources must add up to the Stock Variation of the report")
        check = run.line_ids.filtered(lambda l: l.kind == 'check')
        self.assertTrue(check, "a check line is always shown")
        self.assertAlmostEqual(sum(check.mapped('amount')), 0.0, places=2)


@tagged('post_install', '-at_install')
class TestStockVariationPeriodic(StockVariationSourcesCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company.inventory_valuation = 'periodic'
        cls.category.property_cost_method = 'standard'

    def test_receipts_and_deliveries(self):
        self._receive(10)
        self._deliver(3)
        run = self._run()
        self.assertAlmostEqual(run.variation_amount, 70.0)
        self.assertReconciled(run)
        # Moves made without a purchase / sale order.
        self.assertEqual(self._impact_by_cause(run), {'other_move': 70.0})

    def test_scrap_and_adjustment(self):
        self._receive(10)
        inventory_loss = self.env['stock.location'].search(
            [('usage', '=', 'inventory'), ('company_id', 'in', [self.company.id, False])], limit=1)
        self._move(self.product, 1, self.stock_location, inventory_loss)
        self._move(self.product, 2, self.stock_location, inventory_loss, is_scrap=True)
        run = self._run()
        self.assertReconciled(run)
        impacts = self._impact_by_cause(run)
        self.assertAlmostEqual(impacts.get('adjustment'), -10.0)
        self.assertAlmostEqual(impacts.get('scrap'), -20.0)

    def test_since_last_closing(self):
        with freeze_time('2026-01-15 10:00:00'):
            self._receive(10)
        with freeze_time('2026-01-31 12:00:00'):
            self.company.action_close_stock_valuation(at_date=fields.Date.from_string('2026-01-31'), auto_post=True)
        with freeze_time('2026-02-10 10:00:00'):
            self._deliver(4)
            self.product.standard_price = 12.0
            run = self._run()
        self.assertEqual(run.last_closing_id.date, fields.Date.from_string('2026-01-31'))
        self.assertReconciled(run)
        impacts = self._impact_by_cause(run)
        # The January receipt is already closed: only February shows.
        self.assertNotIn('other_move', {c for c in impacts if impacts[c] == 100.0})
        self.assertAlmostEqual(sum(impacts.values()), run.variation_amount, places=2)
        self.assertIn('revaluation', impacts, "the standard price change is a cost revaluation")

    def test_manual_entry(self):
        self._receive(5)
        journal = self.env['account.journal'].search(
            [('type', '=', 'general'), ('company_id', '=', self.company.id)], limit=1)
        counterpart = self.env['account.account'].search(
            [('account_type', '=', 'expense'), ('company_ids', 'in', self.company.id)], limit=1)
        entry = self.env['account.move'].create({
            'move_type': 'entry', 'journal_id': journal.id, 'date': fields.Date.today(),
            'line_ids': [
                Command.create({'account_id': self.company.account_stock_valuation_id.id, 'debit': 7.0, 'name': 'stock fix'}),
                Command.create({'account_id': counterpart.id, 'credit': 7.0, 'name': 'stock fix'}),
            ],
        })
        entry.action_post()
        run = self._run()
        self.assertReconciled(run)
        self.assertAlmostEqual(self._impact_by_cause(run).get('manual'), -7.0)

    def test_open_from_report_with_account_filter(self):
        self._receive(10)
        report = self.env['account.stock.valuation.report']
        action = report.action_open_variation_sources(date=False, account_ids=[self.company.account_stock_valuation_id.id])
        self.assertEqual(action['res_model'], 'stock.variation.line')
        lines = self.env['stock.variation.line'].search(action['domain'])
        self.assertTrue(lines)
        self.assertEqual(set(lines.account_id.ids), {self.company.account_stock_valuation_id.id})
        other = report.action_open_variation_sources(date=False, account_ids=[-1])
        self.assertFalse(self.env['stock.variation.line'].search(other['domain']))


    def test_inventory_manager_and_auditor_can_open(self):
        self._receive(3)
        for group in ('stock.group_stock_manager', 'account.group_account_readonly'):
            user = self.env['res.users'].create({
                'name': group, 'login': group, 'company_id': self.company.id,
                'company_ids': [Command.set(self.company.ids)],
                'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref(group).id])],
            })
            action = self.env['account.stock.valuation.report'].with_user(user).action_open_variation_sources()
            lines = self.env['stock.variation.line'].with_user(user).search(action['domain'])
            self.assertTrue(lines.mapped('cause'), f"{group} sees the sources")
            # What the list view reads, including the linked documents' names.
            spec = {name: {} for name in ('cause', 'kind', 'amount', 'origin_name', 'description')}
            spec.update({name: {'fields': {'display_name': {}}} for name in (
                'product_id', 'account_id', 'account_move_id', 'picking_id', 'partner_id', 'warehouse_id')})
            self.env['stock.variation.line'].with_user(user).web_search_read(action['domain'], spec)


@tagged('post_install', '-at_install')
class TestStockVariationPerpetual(StockVariationSourcesCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if 'purchase.order' not in cls.env or 'sale.order' not in cls.env:
            cls.skipTest(cls, "needs purchase_stock and sale_stock")
        cls.company.inventory_valuation = 'real_time'
        cls.category.property_cost_method = 'average'
        cls.customer = cls.env['res.partner'].create({'name': 'SVS Customer'})

    def test_orders_net_out_and_only_real_differences_show(self):
        po = self.env['purchase.order'].create({
            'partner_id': self.vendor.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_qty': 10, 'price_unit': 10})],
        })
        po.button_confirm()
        po.picking_ids.button_validate()
        po.action_create_invoice()
        bill = po.invoice_ids
        bill.invoice_date = fields.Date.today()
        bill.invoice_line_ids.write({'quantity': 6, 'price_unit': 11})
        bill.action_post()
        so = self.env['sale.order'].create({
            'partner_id': self.customer.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_uom_qty': 3, 'price_unit': 20})],
        })
        so.action_confirm()
        so.picking_ids.button_validate()
        invoice = so._create_invoices()
        invoice.invoice_line_ids.quantity = 2
        invoice.action_post()
        quant = self.env['stock.quant']._gather(self.product, self.stock_location)
        quant.inventory_quantity = quant.quantity + 1
        quant.action_apply_inventory()

        run = self._run()
        self.assertReconciled(run)
        # Receipt, bill and accrual of the purchase cancel out, same for the sale:
        # the only variation left is the inventory adjustment.
        self.assertEqual(list(self._impact_by_cause(run)), ['adjustment'])
        self.assertAlmostEqual(self._impact_by_cause(run)['adjustment'], run.variation_amount)
        # The accrual lines of the report open the order lines they come from.
        report = self.env['account.stock.valuation.report']
        action = report.action_open_accrual_sources(accrual_type='bill_to_receive')
        self.assertEqual(action['res_model'], 'purchase.order.line')
        self.assertEqual(self.env['purchase.order.line'].search(action['domain']), po.order_line)
        action = report.action_open_accrual_sources(accrual_type='invoice_to_be_issued')
        self.assertEqual(self.env['sale.order.line'].search(action['domain']), so.order_line)
        self.assertFalse(report.action_open_accrual_sources(accrual_type='invoiced_not_delivered'))
        purchase_lines = run.line_ids.filtered(lambda l: l.origin_model == 'purchase.order.line')
        self.assertEqual(set(purchase_lines.mapped('kind')), {'stock_move', 'journal_item', 'accrual_pending'})
        self.assertFalse(any(purchase_lines.mapped('has_impact')))


@tagged('post_install', '-at_install')
class TestStockVariationTour(HttpCase):

    def test_click_stock_variation_line(self):
        company = self.env.company
        company.inventory_valuation = 'periodic'
        product = self.env['product.product'].create({'name': 'SVS Tour', 'is_storable': True, 'standard_price': 4.0})
        warehouse = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        move = self.env['stock.move'].create({
            'product_id': product.id, 'product_uom_qty': 5, 'price_unit': 4.0,
            'location_id': self.env.ref('stock.stock_location_suppliers').id,
            'location_dest_id': warehouse.lot_stock_id.id,
        })
        move._action_confirm()
        move.quantity = 5
        move.picked = True
        move._action_done()
        if 'purchase.order' not in self.env:
            self.skipTest("periodic receipts are named from purchase orders")
        po = self.env['purchase.order'].create({
            'partner_id': self.env['res.partner'].create({'name': 'SVS Tour Vendor'}).id,
            'order_line': [Command.create({'product_id': product.id, 'product_qty': 2, 'price_unit': 4})],
        })
        po.button_confirm()
        po.picking_ids.button_validate()
        self.start_tour('/odoo/action-account.action_report_stock_valuation', 'stock_variation_sources_tour', login='admin')

from odoo import api, fields, models

CAUSES = [
    ('received_not_billed', "Received, not billed"),
    ('delivered_not_invoiced', "Delivered, not invoiced"),
    ('billed_not_received', "Billed, not received"),
    ('invoiced_not_delivered', "Invoiced, not delivered"),
    ('price_difference', "Price / cost difference"),
    ('periodic_in', "Receipts (periodic valuation)"),
    ('periodic_out', "Deliveries (periodic valuation)"),
    ('adjustment', "Inventory adjustment"),
    ('scrap', "Scrap"),
    ('revaluation', "Cost revaluation"),
    ('landed_cost', "Landed costs"),
    ('manufacturing', "Manufacturing / WIP"),
    ('return', "Returns"),
    ('dropship', "Dropship"),
    ('intercompany', "Inter-company / transit"),
    ('other_move', "Stock move without order"),
    ('manual', "Manual journal entry"),
    ('currency', "Currency & rounding"),
    ('prior_period', "Prior-period catch-up"),
    ('unexplained', "Unexplained"),
]

KINDS = [
    ('stock_move', "Stock move"),
    ('journal_item', "Journal item"),
    ('accrual_pending', "Accrued (not posted)"),
    ('reclassification', "Inventory loss reclassification"),
    ('revaluation', "Valuation recomputation"),
    ('opening', "Opening difference"),
    ('check', "Check line"),
]


class StockVariationLine(models.Model):
    _name = 'stock.variation.line'
    _description = "Stock Variation Source"
    _order = 'run_id, cause, product_id, date, id'

    run_id = fields.Many2one('stock.variation.run', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='run_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')

    cause = fields.Selection(CAUSES, required=True, index=True)
    kind = fields.Selection(KINDS, string="Source Type", required=True)
    amount = fields.Monetary(
        string="Variation Impact", currency_field='currency_id', aggregator='sum',
        help="Effect of this source on the Stock Variation line: positive means the inventory "
             "is worth more than the books (stock account will be debited at closing).")
    group_amount = fields.Monetary(
        string="Net of Group", currency_field='currency_id', aggregator=None,
        help="Net impact of all sources sharing the same origin (order line, stock move...). "
             "A receipt and its bill cancel each other: only the difference is a variation.")
    has_impact = fields.Boolean(
        string="Has Impact", index=True,
        help="False when this source is fully offset by other sources of the same origin.")
    group_key = fields.Char(string="Origin Key", index=True)

    account_id = fields.Many2one('account.account', string="Valuation Account", index=True)
    variation_account_id = fields.Many2one('account.account', string="Variation Account")
    product_id = fields.Many2one('product.product', string="Product", index=True)
    categ_id = fields.Many2one('product.category', string="Product Category")
    date = fields.Date()
    description = fields.Char()
    quantity = fields.Float(digits='Product Unit')

    stock_move_id = fields.Many2one('stock.move', string="Stock Move")
    picking_id = fields.Many2one('stock.picking', string="Transfer")
    location_id = fields.Many2one('stock.location', string="From")
    location_dest_id = fields.Many2one('stock.location', string="To")
    warehouse_id = fields.Many2one('stock.warehouse', string="Warehouse")
    move_line_id = fields.Many2one('account.move.line', string="Journal Item")
    account_move_id = fields.Many2one('account.move', string="Journal Entry")
    partner_id = fields.Many2one('res.partner', string="Partner")
    origin_model = fields.Char(string="Origin Model")
    origin_res_id = fields.Many2oneReference(model_field='origin_model', string="Origin Record")
    origin_name = fields.Char(string="Origin")

    document_currency_id = fields.Many2one('res.currency', string="Document Currency")
    amount_currency = fields.Monetary(
        string="Amount in Currency", currency_field='document_currency_id', aggregator=None)

    @api.depends('cause', 'description', 'origin_name')
    def _compute_display_name(self):
        causes = dict(self._fields['cause']._description_selection(self.env))
        for line in self:
            line.display_name = line.origin_name or line.description or causes.get(line.cause)

    def action_open_source(self):
        """ Open the document behind the line: the order, the transfer, the entry... """
        self.ensure_one()
        if self.origin_model and self.origin_res_id:
            record = self.env[self.origin_model].browse(self.origin_res_id).exists()
            if record:
                target = record.order_id if 'order_id' in record._fields and record.order_id else record
                return target._get_records_action()
        for record in (self.picking_id, self.account_move_id, self.stock_move_id, self.product_id):
            if record:
                return record._get_records_action()
        return False

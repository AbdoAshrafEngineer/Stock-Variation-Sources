import csv
import io
import logging
from collections import defaultdict
from datetime import datetime, timedelta

import psycopg2

from odoo import api, fields, models
from odoo.fields import Domain
from odoo.tools import SQL

_logger = logging.getLogger(__name__)

LINE_COLUMNS = (
    'run_id', 'company_id', 'cause', 'kind', 'amount', 'group_amount', 'has_impact', 'group_key',
    'account_id', 'variation_account_id', 'product_id', 'categ_id', 'date', 'description',
    'quantity', 'stock_move_id', 'picking_id', 'location_id', 'location_dest_id',
    'warehouse_id', 'move_line_id', 'account_move_id', 'partner_id', 'origin_model',
    'origin_res_id', 'origin_name', 'document_currency_id', 'amount_currency',
)


class StockVariationRun(models.Model):
    """ One computation of the sources of the Stock Variation line of the Inventory Valuation
    report, for a company at a date.

    The Stock Variation of a valuation account A at date D is, as computed by the core report:

        V(A) = InventoryValue(A, D) - BookBalance(A, D) - Extra(A)

    where Extra holds the pending (not posted) accrual amounts and the inventory loss
    reclassifications. Since the last posted stock closing (date D0, instant T0) this splits
    exactly into:

        V(A) = [InventoryValue(A, D) - InventoryValue(A, T0)]   -> each valued stock move of the
                                                                   window, plus a per-product
                                                                   valuation recomputation rest
             - [BookBalance(A, D) - BookBalance(A, D0)]          -> each posted journal item of
                                                                   the window on A
             - Extra(A)                                          -> each pending accrual line and
                                                                   reclassified move
             + [InventoryValue(A, T0) - BookBalance(A, D0)]      -> opening difference

    Every source is tagged with an origin key (order line, stock move, journal item, ...): a
    receipt, its bill and its accrual share the same key, so they net out and only real
    differences show. A check line compares the total with the figure of the report.
    """
    _name = 'stock.variation.run'
    _description = "Stock Variation Analysis"
    _order = 'id desc'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    date = fields.Date(string="Report Date", help="Empty means today.")
    last_closing_id = fields.Many2one('account.move', string="Last Stock Closing")
    date_from = fields.Datetime(string="Since")
    variation_amount = fields.Monetary(string="Stock Variation (report)", currency_field='currency_id')
    explained_amount = fields.Monetary(string="Explained", currency_field='currency_id')
    unexplained_amount = fields.Monetary(string="Unexplained", currency_field='currency_id')
    line_ids = fields.One2many('stock.variation.line', 'run_id')

    @api.autovacuum
    def _gc_old_runs(self):
        """ Analyses are computed on each click: keep them for a day only. """
        limit = fields.Datetime.now() - timedelta(days=1)
        runs = self.search([('create_date', '<', limit)])
        if runs:
            self.env.cr.execute(SQL("DELETE FROM stock_variation_line WHERE run_id IN %s", tuple(runs.ids)))
            runs.unlink()

    # -------------------------------------------------------------------------
    # Entry point
    # -------------------------------------------------------------------------

    @api.model
    def _create_for_report(self, date=False):
        run = self.create({'company_id': self.env.company.id, 'date': date or False})
        # sudo: the sources are read in full (stock moves, journal items, accruals) so that their
        # total ties to the report; inventory managers and auditors then only see the result lines.
        run.sudo()._compute_sources()
        return run

    def _compute_sources(self):
        self.ensure_one()
        self = self.with_context(allowed_company_ids=self.company_id.ids)
        company = self.company_id
        report = self.env['account.stock.valuation.report'].with_company(company).with_context(
            allowed_company_ids=company.ids)
        date = self.date or False
        currency = company.currency_id

        # Same product / account mapping as the core report.
        accounts_by_product = company.with_context(prefetch_fields=False)._get_accounts_by_product(date)
        valuation_accounts = self.env['account.account'].union(
            [acc['valuation'] for acc in accounts_by_product.values() if acc['valuation']])
        variation_account_by_account = {
            account: account.account_stock_variation_id or company.expense_account_id
            for account in valuation_accounts
        }

        closing = self._get_previous_closing(company, date)
        closing_date = closing.date if closing else False
        closing_instant = closing.closing_datetime if closing else False
        upper_instant = company._to_datetime_upper_bound(date) if date else False
        self.write({
            'last_closing_id': closing.id,
            'date_from': closing_instant,
        })

        builder = _SourceBuilder(self, currency, accounts_by_product, variation_account_by_account)

        # 1. Stock moves of the window and the per-product rest of the valuation.
        builder.add_stock_moves(closing_instant, upper_instant, date)
        # 2. Posted journal items of the window on the valuation accounts.
        builder.add_journal_items(valuation_accounts, closing_date, date)
        # 3. Pending accruals (not posted) and inventory loss reclassifications.
        builder.add_pending_accruals(date)
        builder.add_inventory_loss_reclassifications(report, closing_instant, upper_instant)
        # 4. Opening difference at the last closing.
        if closing:
            builder.add_opening_difference(valuation_accounts, closing_date, closing_instant)

        # 5. Check line against the figure of the report itself.
        report_data = report._get_report_data(date=date)
        variation = report_data['stock_variation']['value']
        variation_by_account = self._get_variation_by_valuation_account(report_data, valuation_accounts)
        builder.add_check_lines(variation_by_account)

        rows = builder.finalize()
        self._insert_lines(rows)
        explained = sum(row['amount'] for row in rows if row['kind'] != 'check')
        self.write({
            'variation_amount': variation,
            'explained_amount': explained,
            'unexplained_amount': currency.round(variation - explained),
        })

    @api.model
    def _get_previous_closing(self, company, date):
        domain = Domain([
            ('inventory_closing', '=', True),
            ('state', '=', 'posted'),
            ('company_id', '=', company.id),
        ])
        if date:
            domain &= Domain([('date', '<=', date)])
        return self.env['account.move'].search(domain, limit=1, order='closing_datetime desc, id desc')

    @api.model
    def _get_variation_by_valuation_account(self, report_data, valuation_accounts):
        """ The report gives one debit/credit line per account (valuation and variation
        accounts). Keep the side booked on the valuation accounts. """
        result = defaultdict(float)
        for line in report_data['stock_variation']['lines']:
            if line['account_id'] in valuation_accounts.ids:
                result[line['account_id']] += line['debit'] - line['credit']
        return result

    def _insert_lines(self, rows):
        """ Analyses can hold hundreds of thousands of sources: bulk load them with COPY. """
        if not rows:
            return
        self.env['stock.variation.line'].flush_model()
        now = fields.Datetime.to_string(fields.Datetime.now())
        uid = self.env.uid
        buffer = io.StringIO()
        writer = csv.writer(buffer, quoting=csv.QUOTE_NOTNULL, lineterminator='\n')
        for row in rows:
            writer.writerow(
                [self._sql_value(row.get(col), col) for col in LINE_COLUMNS] + [uid, uid, now, now])
        buffer.seek(0)
        columns = ', '.join(f'"{col}"' for col in LINE_COLUMNS + ('create_uid', 'write_uid', 'create_date', 'write_date'))
        # COPY does not support the asynchronous wait callback (same as core xml id creation).
        callback = psycopg2.extensions.get_wait_callback()
        psycopg2.extensions.set_wait_callback(None)
        try:
            self.env.cr.copy_expert(
                f"COPY stock_variation_line ({columns}) FROM STDIN WITH (FORMAT csv)", buffer)
        finally:
            psycopg2.extensions.set_wait_callback(callback)
        self.env['stock.variation.line'].invalidate_model()

    @staticmethod
    def _sql_value(value, column):
        if value is False and column != 'has_impact':
            return None
        return value

    # -------------------------------------------------------------------------
    # Actions
    # -------------------------------------------------------------------------

    def action_open_lines(self, account_ids=None):
        self.ensure_one()
        domain = [('run_id', '=', self.id)]
        if account_ids:
            domain += ['|', ('account_id', 'in', account_ids), ('variation_account_id', 'in', account_ids)]
        action = self.env['ir.actions.act_window']._for_xml_id(
            'account_stock_variation_sources.action_stock_variation_line')
        action['domain'] = domain
        action.pop('help', None)  # returned over RPC it would be shown as raw HTML
        action['name'] = self.env._(
            "Stock Variation Sources — %(variation)s",
            variation=self.currency_id.format(self.variation_amount),
        )
        return action


class _SourceBuilder:
    """ Collects the sources as plain dicts, then groups them by origin and names the cause. """

    def __init__(self, run, currency, accounts_by_product, variation_account_by_account):
        self.run = run
        self.env = run.env
        self.company = run.company_id
        self.currency = currency
        self.accounts_by_product = accounts_by_product
        self.account_by_product_id = {
            product.id: accounts['valuation'] for product, accounts in accounts_by_product.items()
            if accounts['valuation']
        }
        self.product_by_id = {product.id: product for product in accounts_by_product}
        self.variation_account_by_account = variation_account_by_account
        self.rows = []
        # Facts per origin, used to name the cause.
        self.groups = defaultdict(lambda: {
            'kinds': set(), 'moves_in': 0, 'moves_out': 0, 'dropship': False, 'periodic': False,
            'journal_types': set(), 'origin_model': False, 'origin_res_id': False,
            'location_cause': False, 'has_earlier_move': False,
        })
        self.move_fields = self.env['stock.move']._fields
        self.aml_fields = self.env['account.move.line']._fields

    # ---- helpers ------------------------------------------------------------

    def _row(self, **vals):
        account = vals.get('account')
        vals.pop('account', None)
        vals['account_id'] = account.id if account else False
        variation_account = self.variation_account_by_account.get(account) if account else False
        vals['variation_account_id'] = variation_account.id if variation_account else False
        if isinstance(vals.get('date'), datetime):
            vals['date'] = fields.Date.context_today(self.run, vals['date'])
        vals['run_id'] = self.run.id
        vals['company_id'] = self.company.id
        vals['amount'] = self.currency.round(vals.get('amount') or 0.0)
        self.rows.append(vals)
        group = self.groups[vals['group_key']]
        group['kinds'].add(vals['kind'])
        if vals.get('origin_model') and not group['origin_model']:
            group['origin_model'] = vals['origin_model']
            group['origin_res_id'] = vals['origin_res_id']
        return group

    def _origin_of_move(self, move):
        if 'purchase_line_id' in self.move_fields and move.purchase_line_id:
            line = move.purchase_line_id
        elif 'sale_line_id' in self.move_fields and move.sale_line_id:
            line = move.sale_line_id
        else:
            return f'stock.move,{move.id}', 'stock.move', move.id, move.reference or move.display_name
        return f'{line._name},{line.id}', line._name, line.id, line.order_id.display_name

    @staticmethod
    def _location_cause(move):
        if move.is_scrap:
            return 'scrap'
        usages = {move.location_id.usage, move.location_dest_id.usage}
        if 'production' in usages:
            return 'manufacturing'
        if 'inventory' in usages:
            return 'adjustment'
        if 'transit' in usages:
            return 'intercompany'
        if move.location_id.usage == 'customer' or move.location_dest_id.usage == 'supplier':
            return 'return'
        return 'other_move'

    # ---- 1. stock moves -----------------------------------------------------

    def add_stock_moves(self, from_instant, to_instant, date):
        products = self.env['product.product'].browse(list(self.account_by_product_id))
        if not products:
            return
        move_domain = Domain([
            ('company_id', '=', self.company.id),
            ('product_id', 'in', products.ids),
            ('state', '=', 'done'),
            '|', ('is_in', '=', True), ('is_out', '=', True),
        ])
        if from_instant:
            move_domain &= Domain([('date', '>', from_instant)])
        if to_instant:
            move_domain &= Domain([('date', '<=', to_instant)])
        moves = self.env['stock.move'].search(move_domain, order='date, id')

        move_value_by_product = defaultdict(float)
        for move in moves:
            product = move.product_id
            account = self.account_by_product_id[product.id]
            key, origin_model, origin_id, origin_name = self._origin_of_move(move)
            group = self._row(
                kind='stock_move', amount=move.value, group_key=key, account=account,
                product_id=product.id, categ_id=product.categ_id.id, date=move.date,
                description=move.reference or move.display_name, quantity=move.quantity * (1 if move.is_in else -1),
                stock_move_id=move.id, picking_id=move.picking_id.id, location_id=move.location_id.id,
                location_dest_id=move.location_dest_id.id,
                warehouse_id=(move.warehouse_id or move.location_dest_id.warehouse_id or move.location_id.warehouse_id).id,
                partner_id=(move.partner_id or move.picking_id.partner_id).id,
                origin_model=origin_model, origin_res_id=origin_id, origin_name=origin_name,
            )
            group['moves_in' if move.is_in else 'moves_out'] += 1
            group['dropship'] |= move.is_dropship
            group['periodic'] |= product.valuation == 'periodic'
            group['location_cause'] = group['location_cause'] or self._location_cause(move)
            move_value_by_product[product] += move.value

        # Inventory value change per product: what the moves do not explain is a recomputation
        # of the value (standard price change, AVCO/FIFO re-run, back-dated move...).
        value_now = self._total_value_by_product(products, date)
        value_before = self._total_value_by_product(products, from_instant) if from_instant else {}
        revalued_products = set()
        if from_instant:
            revaluation_domain = Domain([('product_id', 'in', products.ids), ('date', '>', from_instant)])
            if to_instant:
                revaluation_domain &= Domain([('date', '<=', to_instant)])
            revalued_products = set(self.env['product.value'].search(revaluation_domain).product_id.ids)
        for product in products:
            rest = value_now.get(product.id, 0.0) - value_before.get(product.id, 0.0) - move_value_by_product[product]
            if self.currency.is_zero(rest):
                continue
            key = f'product.product,{product.id}'
            group = self._row(
                kind='revaluation', amount=rest, group_key=key,
                account=self.account_by_product_id[product.id], product_id=product.id,
                categ_id=product.categ_id.id, description=self.env._("%s moved at an older cost, valued today at the current cost", product.display_name),
                origin_model='product.product', origin_res_id=product.id, origin_name=product.display_name,
            )
            group['revalued'] = product.id in revalued_products or not from_instant

    def _total_value_by_product(self, products, at):
        result = {}
        # sudo: valuation reads kit BoMs and quants the accountant may not read, as in core.
        for product in products.sudo().with_company(self.company).with_context(to_date=at):
            result[product.id] = product.total_value
        return result

    # ---- 2. journal items ---------------------------------------------------

    def add_journal_items(self, valuation_accounts, from_date, to_date):
        if not valuation_accounts:
            return
        domain = Domain([
            ('account_id', 'in', valuation_accounts.ids),
            ('company_id', '=', self.company.id),
            ('parent_state', '=', 'posted'),
        ])
        if from_date:
            domain &= Domain([('date', '>', from_date)])
        if to_date:
            domain &= Domain([('date', '<=', to_date)])
        amls = self.env['account.move.line'].search(domain, order='date, id')
        accrual_moves, accrual_lines_by_move = self._get_accrual_moves(amls.move_id)
        landed_moves = self.env['account.move']
        landed_stock_move = {}
        if 'stock.landed.cost' in self.env:
            # sudo: only reading which receipt a landed cost entry belongs to.
            landed_costs = self.env['stock.landed.cost'].sudo().search([('account_move_id', 'in', amls.move_id.ids)])
            landed_moves = landed_costs.account_move_id
            for cost in landed_costs:
                for adjustment in cost.valuation_adjustment_lines.filtered('move_id'):
                    landed_stock_move.setdefault((cost.account_move_id.id, adjustment.product_id.id), (adjustment.move_id, cost))
        exchange_journal = self.company.currency_exchange_journal_id

        for aml in amls:
            entry = aml.move_id
            key, origin_model, origin_id, origin_name = self._origin_of_aml(aml)
            product = aml.product_id
            description = aml.name or entry.display_name
            stock_move, landed_cost = landed_stock_move.get((entry.id, product.id), (False, False))
            if stock_move and key.startswith('account.move.line,'):
                # A landed cost belongs with the receipt it re-values: both change by the same amount.
                key, origin_model, origin_id, origin_name = self._origin_of_move(stock_move)
                description = self.env._("Landed cost %(cost)s on %(receipt)s", cost=landed_cost.name, receipt=stock_move.reference)
            if entry in accrual_moves and key.startswith('account.move.line,'):
                order_line = self._match_accrual_line(aml, accrual_lines_by_move.get(entry))
                if order_line:
                    key = f'{order_line._name},{order_line.id}'
                    origin_model, origin_id, origin_name = order_line._name, order_line.id, order_line.order_id.display_name
                    product = product or order_line.product_id
            group = self._row(
                kind='journal_item', amount=-aml.balance, group_key=key, account=aml.account_id,
                product_id=product.id, categ_id=product.categ_id.id,
                date=aml.date,
                description=description,
                quantity=aml.quantity if aml.product_id else 0.0,
                move_line_id=aml.id, account_move_id=entry.id, partner_id=aml.partner_id.id,
                origin_model=origin_model, origin_res_id=origin_id, origin_name=origin_name,
                document_currency_id=aml.currency_id.id if aml.currency_id != self.currency else False,
                amount_currency=-aml.amount_currency if aml.currency_id != self.currency else 0.0,
            )
            if entry in accrual_moves or entry.inventory_closing:
                group['journal_types'].add('accrual')
            elif entry in landed_moves:
                group['journal_types'].add('landed_cost')
            elif exchange_journal and entry.journal_id == exchange_journal:
                group['journal_types'].add('currency')
            elif entry.move_type in ('in_invoice', 'in_refund', 'in_receipt'):
                group['journal_types'].add('bill')
            elif entry.move_type in ('out_invoice', 'out_refund', 'out_receipt'):
                group['journal_types'].add('invoice')
            else:
                group['journal_types'].add('manual')
            if origin_model in ('purchase.order.line', 'sale.order.line') and not group.get('checked_earlier'):
                group['checked_earlier'] = True
                group['has_earlier_move'] = self._has_move_before(origin_model, origin_id)

    def _origin_of_aml(self, aml):
        if 'purchase_line_id' in self.aml_fields and aml.purchase_line_id:
            line = aml.purchase_line_id
            return f'{line._name},{line.id}', line._name, line.id, line.order_id.display_name
        if aml.display_type == 'cogs' and aml.cogs_origin_id:
            origin = aml.cogs_origin_id
            if 'sale_line_ids' in origin._fields and origin.sale_line_ids:
                line = origin.sale_line_ids[:1]
                return f'{line._name},{line.id}', line._name, line.id, line.order_id.display_name
            if 'purchase_line_id' in origin._fields and origin.purchase_line_id:
                line = origin.purchase_line_id
                return f'{line._name},{line.id}', line._name, line.id, line.order_id.display_name
        if aml.cogs_move_ids:
            move = aml.cogs_move_ids[:1]
            key, model, res_id, name = self._origin_of_move(move)
            return key, model, res_id, name
        if 'sale_line_ids' in self.aml_fields and aml.sale_line_ids:
            line = aml.sale_line_ids[:1]
            return f'{line._name},{line.id}', line._name, line.id, line.order_id.display_name
        if aml.stock_move_id:
            return self._origin_of_move(aml.stock_move_id)
        return f'account.move.line,{aml.id}', 'account.move', aml.move_id.id, aml.move_id.display_name

    def _get_accrual_moves(self, moves):
        """ Accrual entries (and their reversals) created from orders, with their order lines. """
        lines_by_move = defaultdict(list)
        candidates = moves | moves.reversed_entry_id
        for model in ('purchase.order.line', 'sale.order.line'):
            if model in self.env and 'accrual_move_ids' in self.env[model]._fields:
                # sudo: only reading which order lines an accrual entry was made from.
                lines = self.env[model].sudo().search([('accrual_move_ids', 'in', candidates.ids)])
                for line in lines:
                    for accrual in line.accrual_move_ids & candidates:
                        lines_by_move[accrual].append(line)
        result = {}
        for move in moves:
            lines = lines_by_move.get(move) or lines_by_move.get(move.reversed_entry_id)
            if lines:
                result[move] = lines
        return self.env['account.move'].union(result), result

    @staticmethod
    def _match_accrual_line(aml, order_lines):
        """ Accrual journal items carry no order line, only a label like
        'P00012 - Widget; 6.0 Billed, 10.0 Received at ...'. Match it back to its line. """
        if not order_lines:
            return False
        label = aml.name or ''
        matches = [
            line for line in order_lines
            if label.startswith(f'{line.order_id.display_name} - ')
            and (aml.product_id == line.product_id
                 or label[len(line.order_id.display_name) + 3:].startswith(
                     (line.name or line.product_id.name or '')[:19]))
        ]
        return matches[0] if len(matches) == 1 else False

    def _has_move_before(self, origin_model, origin_id):
        field = 'purchase_line_id' if origin_model == 'purchase.order.line' else 'sale_line_id'
        if field not in self.move_fields:
            return False
        domain = [(field, '=', origin_id), ('state', '=', 'done')]
        if self.run.date_from:
            domain.append(('date', '<=', self.run.date_from))
        else:
            return False
        return bool(self.env['stock.move'].search_count(domain, limit=1))

    # ---- 3. pending accruals and reclassifications --------------------------

    def add_pending_accruals(self, date):
        """ The report deducts the not-yet-posted accrual amounts on the valuation accounts
        (the inventory part of Bills to Receive, Invoices to be Issued...). They are computed
        here line by line with the same core hooks, without changing them. """
        company = self.company.with_context(tz=self.company._get_company_tz())
        candidates_by_type = company._get_accrual_candidate_lines(date=date)
        entry_date = date or fields.Date.context_today(company)
        valuation_ids = {account.id for account in self.variation_account_by_account}
        for accrual_type, candidate_lines in candidates_by_type.items():
            if not candidate_lines:
                continue
            wizard = self.env['account.accrued.orders.wizard'].with_context(
                active_model=candidate_lines._name,
                active_ids=candidate_lines.ids,
                accrual_entry_date=fields.Date.to_string(entry_date),
                accrual_allow_mixed_currencies=True,
            ).new({'company_id': company.id, 'date': entry_date, 'accrual_type': accrual_type})
            for line in candidate_lines:
                vals_list, counterpart_vals_list = wizard._get_accrual_pending_cogs_vals(line, entry_date)
                for vals in vals_list + counterpart_vals_list:
                    if vals['account_id'] not in valuation_ids:
                        continue
                    balance = vals['debit'] - vals['credit']
                    account = self.env['account.account'].browse(vals['account_id'])
                    key = f'{line._name},{line.id}'
                    self._row(
                        kind='accrual_pending', amount=-balance, group_key=key, account=account,
                        product_id=line.product_id.id, categ_id=line.product_id.categ_id.id,
                        date=entry_date,
                        description=vals.get('name'), partner_id=line.order_id.partner_id.id,
                        origin_model=line._name, origin_res_id=line.id, origin_name=line.order_id.display_name,
                    )

    def add_inventory_loss_reclassifications(self, report, from_instant, to_instant):
        """ Same moves and amounts as `res.company._get_location_valuation_vals` for the
        inventory loss locations having their own account, one source per move. """
        if not report._must_include_inventory_loss():
            return
        locations = self.env['stock.location'].search([
            ('usage', '=', 'inventory'),
            ('valuation_account_id', '!=', False),
            ('company_id', '=', self.company.id),
        ])
        if not locations:
            return
        base = Domain([
            ('company_id', '=', self.company.id),
            ('product_id.is_storable', '=', True),
            ('product_id.valuation', '=', 'periodic'),
        ])
        if from_instant:
            base &= Domain([('date', '>', from_instant)])
        if to_instant:
            base &= Domain([('date', '<=', to_instant)])
        Move = self.env['stock.move']
        for sign, domain in (
            (1, base & Domain([('is_out', '=', True), ('location_dest_id', 'in', locations.ids)])),
            (-1, base & Domain([('is_in', '=', True), ('location_id', 'in', locations.ids)])),
        ):
            for move in Move.search(domain):
                product = move.product_id
                stock_account = product.categ_id.property_stock_valuation_account_id or self.company.account_stock_valuation_id
                balance = sign * move.value
                key, origin_model, origin_id, origin_name = self._origin_of_move(move)
                # The reclassification credits/debits the stock account by -balance: the report
                # deducts it from the variation.
                self._row(
                    kind='reclassification', amount=balance, group_key=key, account=stock_account,
                    product_id=product.id, categ_id=product.categ_id.id, date=move.date,
                    description=self.env._("Reclassified to %s", (move.location_dest_id if sign == 1 else move.location_id).valuation_account_id.display_name),
                    stock_move_id=move.id, picking_id=move.picking_id.id,
                    location_id=move.location_id.id, location_dest_id=move.location_dest_id.id,
                    origin_model=origin_model, origin_res_id=origin_id, origin_name=origin_name,
                )

    # ---- 4. opening ----------------------------------------------------------

    def add_opening_difference(self, valuation_accounts, closing_date, closing_instant):
        inventory_before = defaultdict(float)
        products = self.env['product.product'].browse(list(self.account_by_product_id))
        value_at_closing = self._total_value_by_product(products, closing_instant)
        for product_id, value in value_at_closing.items():
            inventory_before[self.account_by_product_id[product_id]] += value

        # A cost changed after the closing also changes the value of the stock held at the
        # closing (core values the past quantities at the cost then known). For standard
        # cost products, the cost at the closing is the old cost of the first change after it.
        retro_by_account = defaultdict(float)
        changes = self.env['product.value'].search(
            [('product_id', 'in', products.ids), ('date', '>', closing_instant), ('move_id', '=', False)],
            order='date, id')
        first_change = {}
        for change in changes:
            first_change.setdefault(change.product_id, change)
        for product, change in first_change.items():
            if product.cost_method != 'standard' or product.lot_valuated:
                continue
            qty_then = product.sudo().with_company(self.company)._with_valuation_context().with_context(
                to_date=closing_instant).qty_available
            retro = value_at_closing.get(product.id, 0.0) - qty_then * change.old_cost
            if self.currency.is_zero(retro):
                continue
            account = self.account_by_product_id[product.id]
            retro_by_account[account] += retro
            group = self._row(
                kind='revaluation', amount=retro, group_key=f'product.product,{product.id}', account=account,
                product_id=product.id, categ_id=product.categ_id.id, date=change.date, quantity=qty_then,
                description=self.env._("Cost change of %(product)s from %(old)s to %(new)s on the stock held at the closing",
                                       product=product.display_name, old=change.old_cost, new=change.new_cost),
                origin_model='product.product', origin_res_id=product.id, origin_name=product.display_name,
            )
            group['revalued'] = True

        books_before = dict(self.env['account.move.line']._read_group(
            [('account_id', 'in', valuation_accounts.ids), ('company_id', '=', self.company.id),
             ('parent_state', '=', 'posted'), ('date', '<=', closing_date)],
            ['account_id'], ['balance:sum'],
        ))
        for account in valuation_accounts:
            amount = inventory_before.get(account, 0.0) - books_before.get(account, 0.0) - retro_by_account[account]
            if self.currency.is_zero(amount):
                continue
            self._row(
                kind='opening', amount=amount, group_key=f'opening,{account.id}', account=account,
                description=self.env._("Difference left at the last stock closing (%s), or back-dated changes since",
                                       fields.Date.to_string(closing_date)),
                origin_model='account.move', origin_res_id=self.run.last_closing_id.id,
                origin_name=self.run.last_closing_id.display_name,
            )

    # ---- 5. check -------------------------------------------------------------

    def add_check_lines(self, variation_by_account_id):
        explained = defaultdict(float)
        for row in self.rows:
            explained[row['account_id']] += row['amount']
        for account in self.variation_account_by_account:
            rest = variation_by_account_id.get(account.id, 0.0) - explained.get(account.id, 0.0)
            self._row(
                kind='check', amount=rest, group_key=f'check,{account.id}', account=account,
                description=self.env._("Check: Stock Variation of the report minus the sources above"),
            )

    # ---- naming the causes ----------------------------------------------------

    def finalize(self):
        net_by_key = defaultdict(float)
        for row in self.rows:
            net_by_key[row['group_key']] += row['amount']
        cause_by_key = {
            key: self._cause(key, group, self.currency.round(net_by_key[key]))
            for key, group in self.groups.items()
        }
        for row in self.rows:
            key = row['group_key']
            net = self.currency.round(net_by_key[key])
            row['group_amount'] = net
            row['cause'] = cause_by_key[key]
            row['has_impact'] = row['kind'] == 'check' or not self.currency.is_zero(net)
        return self.rows

    def _cause(self, key, group, net):
        kinds = group['kinds']
        if 'check' in kinds:
            return 'unexplained'
        if 'opening' in kinds:
            return 'prior_period'
        if 'revaluation' in kinds:
            if group.get('revalued'):
                return 'revaluation'
            # A cent left by the average cost rounding is not worth an investigation.
            return 'currency' if abs(net) <= self.currency.rounding * 2 else 'unexplained'
        has_moves = 'stock_move' in kinds
        journal_types = group['journal_types']
        model = group['origin_model']
        is_order = key.startswith(('purchase.order.line,', 'sale.order.line,'))
        is_purchase = key.startswith('purchase.order.line,')

        if group['dropship']:
            return 'dropship'
        if has_moves and not is_order:
            return group['location_cause'] or 'other_move'
        if has_moves:
            only_returns = (group['moves_out'] and not group['moves_in']) if is_purchase else (group['moves_in'] and not group['moves_out'])
            if only_returns:
                return 'return'
            if group['periodic'] and not journal_types:
                return 'periodic_in' if is_purchase else 'periodic_out'
            if 'landed_cost' in journal_types:
                return 'landed_cost'
            if journal_types - {'accrual'}:
                small = not self.currency.is_zero(net) and abs(net) <= self.currency.rounding * 2
                return 'currency' if small else 'price_difference'
            return 'received_not_billed' if is_purchase else 'delivered_not_invoiced'
        # No stock move in the window.
        if journal_types == {'accrual'} or (not journal_types and 'accrual_pending' in kinds):
            return 'prior_period'
        if 'landed_cost' in journal_types:
            return 'landed_cost'
        if 'currency' in journal_types:
            return 'currency'
        if is_order:
            if group['has_earlier_move']:
                return 'prior_period'
            return 'billed_not_received' if is_purchase else 'invoiced_not_delivered'
        if 'bill' in journal_types:
            return 'billed_not_received'
        if 'invoice' in journal_types:
            return 'invoiced_not_delivered'
        if 'reclassification' in kinds:
            return 'adjustment'
        if 'accrual' in journal_types:
            return 'prior_period'
        return 'manual'

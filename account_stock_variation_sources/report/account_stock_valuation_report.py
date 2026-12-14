from odoo import api, models


class AccountStockValuationReport(models.AbstractModel):
    _inherit = 'account.stock.valuation.report'

    @api.model
    def action_open_variation_sources(self, date=False, account_ids=None):
        """ Called when the user clicks the Stock Variation line (or one of its account lines)
        of the Inventory Valuation report. """
        date = self._normalize_report_date(date)
        run = self.env['stock.variation.run']._create_for_report(date=date)
        return run.action_open_lines(account_ids=account_ids)

    @api.model
    def action_open_accrual_sources(self, date=False, accrual_type=False):
        """ Read-only drill-down of an Accruals line (Bills to Receive, Invoices to be Issued...):
        the order lines core accrues for it, computed by the standard hook. Nothing is posted. """
        date = self._normalize_report_date(date)
        company = self.env.company.with_context(tz=self.env.company._get_company_tz())
        lines = company._get_accrual_candidate_lines(date=date).get(accrual_type)
        if not lines:
            return False
        labels = {
            'bill_to_receive': self.env._("Bills to Receive"),
            'billed_not_received': self.env._("Billed Not Received"),
            'invoice_to_be_issued': self.env._("Invoices to be Issued"),
            'invoiced_not_delivered': self.env._("Invoiced Not Delivered"),
        }
        return {
            'type': 'ir.actions.act_window',
            'name': labels.get(accrual_type, self.env._("Accruals")),
            'res_model': lines._name,
            'domain': [('id', 'in', lines.ids)],
            'views': [(False, 'list'), (False, 'form')],
            'context': {'create': False},
        }

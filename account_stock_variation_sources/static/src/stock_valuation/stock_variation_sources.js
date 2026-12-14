import { patch } from "@web/core/utils/patch";
import { serializeDate } from "@web/core/l10n/dates";

import { StockValuationReport } from "@account/components/stock_valuation/stock_valuation_report";

const { DateTime } = luxon;

patch(StockValuationReport.prototype, {
    /**
     * Account lines of the Stock Variation section, each one clickable to open the sources
     * booked on that account only.
     */
    get stockVariationSublines() {
        return (this.data.stock_variation?.lines || []).map((line) => ({
            ...line,
            method: () => this.openVariationSources([parseInt(line.account_id)]),
        }));
    },

    /**
     * Accrual type lines (Bills to Receive, Invoices to be Issued...), each one clickable to
     * open the order lines it is computed from. Read-only: the accrual itself is standard.
     */
    get accrualSublines() {
        return (this.data.accrual?.lines || []).map((line) =>
            line.accrual_type
                ? { ...line, method: () => this.openAccrualSources(line.accrual_type) }
                : line
        );
    },

    async openAccrualSources(accrualType) {
        const date = this.controller.state.date;
        const isToday = !date || serializeDate(date) === serializeDate(DateTime.now());
        const action = await this.orm.call(
            "account.stock.valuation.report",
            "action_open_accrual_sources",
            [],
            { date: isToday ? false : serializeDate(date), accrual_type: accrualType }
        );
        return action && this.actionService.doAction(action);
    },

    async openVariationSources(accountIds = false) {
        const date = this.controller.state.date;
        const isToday = !date || serializeDate(date) === serializeDate(DateTime.now());
        const action = await this.orm.call(
            "account.stock.valuation.report",
            "action_open_variation_sources",
            [],
            {
                date: isToday ? false : serializeDate(date),
                account_ids: accountIds && accountIds.length ? accountIds : false,
            }
        );
        return this.actionService.doAction(action);
    },
});

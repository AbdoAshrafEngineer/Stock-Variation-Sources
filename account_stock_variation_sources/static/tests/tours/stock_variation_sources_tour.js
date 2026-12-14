import { registry } from "@web/core/registry";

registry.category("web_tour.tours").add("stock_variation_sources_tour", {
    steps: () => [
        {
            content: "Click the Stock Variation line of the Inventory Valuation report",
            trigger: "a:contains('Stock Variation')",
            run: "click",
        },
        {
            content: "The sources open, grouped by cause",
            trigger: ".o_list_view .o_group_name:contains('Receipts (periodic valuation)')",
        },
        {
            content: "The check line is there",
            trigger: ".o_list_view .o_group_name:contains('Unexplained')",
        },
    ],
});

import { Component, onMounted, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";

class DaycareDashboard extends Component {
    static template = "golok_preschool_daycare_management.Dashboard";
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.state = proxy({ data: null, busy: true, error: "", centre: false, room: false, start: "", end: "" });
        this.icons = { children: "group", bookings: "calendar_month", attendance: "schedule", pickup: "check_circle",
            places: "meeting_room", extra: "hourglass_empty", posted: "receipt_long" };
        onMounted(() => {
            this.refresh();
            this.timer = setInterval(() => {
                if (!document.hidden && !this.state.busy && !this.state.error) {
                    this.refresh();
                }
            }, 60000);
        });
        onWillUnmount(() => clearInterval(this.timer));
    }

    async refresh() {
        const s = this.state;
        s.busy = true;
        s.error = "";
        try {
            const data = await this.orm.call("daycare.centre", "dashboard", [s.centre, s.room, s.start, s.end]);
            s.data = data;
            if (data.centre) {
                Object.assign(s, {centre: data.centre, room: data.room, start: data.start, end: data.end});
            }
        } catch (e) {
            s.error = e.data?.message || "Could not load the dashboard. Check your filters or access and retry.";
        } finally {
            s.busy = false;
        }
    }

    change(key, event) {
        const s = this.state;
        const value = event.target.value;
        s[key] = ["room", "centre"].includes(key) ? Number(value) || false : value;
        if (key === "centre") {
            s.room = false;
        }
        this.refresh();
    }

    open(card) {
        const views = [[card.view || false, "list"]];
        if (card.model !== "daycare.attendance") {
            views.push([false, "form"]);
        }
        return this.action.doAction({
            type: "ir.actions.act_window", name: card.label, res_model: card.model,
            views, domain: JSON.parse(JSON.stringify(card.domain)), context: {create: false},
        });
    }
}
registry.category("actions").add("golok_daycare_dashboard", DaycareDashboard);

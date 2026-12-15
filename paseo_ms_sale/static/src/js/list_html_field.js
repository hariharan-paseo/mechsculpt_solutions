import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { patch } from "@web/core/utils/patch";
import { getActiveHotkey } from "@web/core/hotkeys/hotkey_utils";
import { ListRenderer } from "@web/views/list/list_renderer";
import { htmlField } from "@html_editor/fields/html_field";

/**
 * Odoo 20 forces Html fields to read-only inside list views
 * (htmlField.extractProps sets readonly when viewType === "list").
 * This widget reuses the standard Html field but builds its props as in a
 * form view, so the line is editable like any other column while the row
 * is in edition.
 *
 * Usage: <field name="product_description" widget="paseo_list_html"/>
 */
export const paseoListHtmlField = {
    ...htmlField,
    displayName: _t("Html (editable in list)"),
    extractProps(fieldInfo, dynamicInfo) {
        return htmlField.extractProps({ ...fieldInfo, viewType: "form" }, dynamicInfo);
    },
};

registry.category("fields").add("paseo_list_html", paseoListHtmlField);

/**
 * Let Enter create a new line inside the editor instead of saving the row
 * and jumping to the next line (same behaviour Odoo already has for textareas).
 */
patch(ListRenderer.prototype, {
    onCellKeydown(ev) {
        if (ev.target.isContentEditable && getActiveHotkey(ev) === "enter") {
            return;
        }
        return super.onCellKeydown(...arguments);
    },
});

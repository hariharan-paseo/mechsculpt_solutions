# -*- coding: utf-8 -*-
"""20.0.1.32.0 saved GST / NONGST on expenses; paseo_ms_expense uses gst / non_gst."""


def migrate(cr, version):
    cr.execute("UPDATE hr_expense SET gst_status = CASE gst_status WHEN 'GST' THEN 'gst' ELSE 'non_gst' END"
               " WHERE gst_status IN ('GST', 'NONGST')")

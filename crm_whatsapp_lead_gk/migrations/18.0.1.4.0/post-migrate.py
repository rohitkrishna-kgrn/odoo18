def migrate(cr, version):
    """Tag the WhatsApp leads received before the default tag existed."""
    cr.execute("""
        INSERT INTO crm_tag_rel (lead_id, tag_id)
        SELECT l.id, d.res_id
          FROM crm_lead l
          JOIN ir_model_data d ON d.module = 'crm_whatsapp_lead_gk' AND d.name = 'crm_tag_whatsapp'
         WHERE l.lead_source_type = 'whatsapp'
            ON CONFLICT DO NOTHING""")

def post_init_hook(env):
    """Classify the leads that existed before this module.

    Plain SQL on purpose: an ORM write would touch write_date and leave
    tracking / journey entries on every historical lead.
    """
    env.cr.execute("""
        UPDATE crm_lead l
           SET lead_source_type = CASE
               WHEN EXISTS (SELECT 1 FROM crm_mail_lead m WHERE m.lead_id = l.id) THEN 'mail'
               WHEN l.create_uid IS NULL OR l.create_uid IN %s THEN 'other'
               ELSE 'manual' END
         WHERE l.whatsapp_message_id IS NULL
    """, [(env.ref('base.user_root').id, env.ref('base.public_user').id)])
    env['crm.lead'].invalidate_model(['lead_source_type'])

OLD_NAME = 'crm_whatsapp_webhook_gk'
NEW_NAME = 'crm_whatsapp_lead_gk'


def pre_init_hook(env):
    """Take over from the module's former name.

    The records keep their ids: only the module that owns them changes, so the
    token, leads, menus and access rights survive.
    """
    cr = env.cr
    cr.execute("SELECT id FROM ir_module_module WHERE name = %s AND state != 'uninstalled'", [OLD_NAME])
    row = cr.fetchone()
    if not row:
        return
    old_id = row[0]
    cr.execute("SELECT id FROM ir_module_module WHERE name = %s", [NEW_NAME])
    new_id = cr.fetchone()[0]
    cr.execute("UPDATE ir_model_data SET module = %s WHERE module = %s", [NEW_NAME, OLD_NAME])
    cr.execute("UPDATE ir_model_constraint SET module = %s WHERE module = %s", [new_id, old_id])
    cr.execute("UPDATE ir_model_relation SET module = %s WHERE module = %s", [new_id, old_id])
    cr.execute("DELETE FROM ir_model_data WHERE module = 'base' AND name = %s", ['module_' + OLD_NAME])
    cr.execute("DELETE FROM ir_module_module WHERE id = %s", [old_id])
    env.registry.clear_all_caches()
    env.invalidate_all()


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

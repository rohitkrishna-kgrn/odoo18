from odoo import api, SUPERUSER_ID


def migrate(cr, version):
    """The project-creation mail template is noupdate and was written in the
    old ${...} syntax, so every mail went out with the placeholders unrendered
    (subject "New Project Created: ${object.name}", undeliverable To).
    Bring the stored record in line with data/email_template.xml."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    template = env.ref('project_extended_rk.project_creation_email_template', raise_if_not_found=False)
    if not template:
        return
    template.write({
        'subject': 'New Project Created: {{ object.name }}',
        'email_to': '{{ object.user_id.email }}',
        'body_html': (
            '<p>Hello <t t-out="object.user_id.name"/>,</p>'
            '<p>A new project <strong t-out="object.name"/> has been created and assigned to you.</p>'
            '<p>Customer: <t t-out="object.partner_id.name"/></p>'
            '<p>Budgeted Amount: <t t-out="object.budgeted_amount"/></p>'
        ),
    })

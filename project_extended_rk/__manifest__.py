{
    'name': 'Project Extended RK',
    'version': '1.18',
    'depends': ['project', 'sale', 'sale_timesheet', 'account', 'hr_timesheet', 'crm_extended_rk', 'aml_automation_extended_rk'],
    'author': 'Rohit',
    'category': 'Project',
    'data': [
        'security/ir.model.access.csv',
        'security/deadline_alert_groups.xml',
        'security/res_users_view.xml',
        # project_project_views.xml must load first: it is what stops
        # referencing the removed 'deadline' field, and project_groups.xml
        # revalidates the same inheritance tree when it is written.
        'views/project_project_views.xml',
        'views/project_groups.xml',
        'views/project_team_views.xml',
        'views/project_task_views.xml',
        'views/deadline_alert_views.xml',
        'views/deadline_alert_digest_views.xml',
        'views/engagement_tracking_views.xml',
        'views/project_invoice_alert_views.xml',
        'wizards/sale_order_advance_wizard_view.xml',
        'wizards/deadline_alert_test_wizard_view.xml',
        'data/email_template.xml',
        'data/deadline_alert_cron.xml',
        'data/deadline_alert_digest_mail.xml',
        'report/kgrn_pdf_logo.xml',
        'report/deadline_alert_digest_report.xml',
        'data/project_hold_stage.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'project_extended_rk/static/src/js/task_date_range_filter.js',
            'project_extended_rk/static/src/xml/task_date_range_filter.xml',
        ],
    },
    'installable': True,
    'auto_install': False,
    'application': False,
}

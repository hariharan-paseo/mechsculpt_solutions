{
    'name': 'HR Announcements',
    'version': '20.0.1.0.0',
    'category': 'Human Resources',
    'summary': 'Company, department and job position announcements, read and acknowledged by the employees',
    'author': 'Odoo',
    'maintainer': 'Odoo',
    'license': 'LGPL-3',
    'depends': ['mail','hr','base'],
    'data': [
        'security/groups.xml',
        'security/ir.access.csv',
        'views/hr_announcement_views.xml',
    ]

}

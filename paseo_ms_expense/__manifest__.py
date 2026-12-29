{
    "name": "Expense Custom Fields",
    "author": "Paseo",
    "version": "20.0.0.0.1",
    "category": "Human Resources/Expenses",
    "summary": "Move custom expense fields from Studio into a custom module",
    "depends": ["hr_expense"],
    "data": [
        'views/hr_expense_views.xml',
        'data/access.xml'
    ],
    "installable": True,
    "application": False,
    "license": "LGPL-3",
}

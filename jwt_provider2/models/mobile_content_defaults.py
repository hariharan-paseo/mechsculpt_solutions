# -*- coding: utf-8 -*-
"""
Default texts for the mobile app pages that management can change in
Settings > General Settings > Mobile App.

{company_name} in any text is replaced by the company name when the API sends it.
"""

DEFAULT_PRIVACY_POLICY = """
<h3>Privacy Policy</h3>
<p>This policy explains how {company_name} ("we", "the company") collects, uses and protects
your information when you use the employee mobile application.</p>

<h4>1. Information we collect</h4>
<ul>
    <li><strong>Profile details:</strong> name, employee ID, badge ID, job position, department,
        work email, phone number and profile photo, as stored in the company HR system.</li>
    <li><strong>Login details:</strong> your PIN, MPIN and app password are stored only in encrypted
        (hashed) form and are never shown to anyone.</li>
    <li><strong>Attendance:</strong> check-in and check-out times, check-in type (office, customer site or
        home) and the job order you worked on.</li>
    <li><strong>Work records:</strong> expenses, receipts, photos, documents, permission and break requests,
        and customer enquiries (RFQs) that you submit from the app.</li>
    <li><strong>Device details:</strong> app version, device platform and IP address, used for security
        and support.</li>
</ul>

<h4>2. How we use your information</h4>
<ul>
    <li>To record attendance, working hours, overtime and time off for payroll.</li>
    <li>To process expenses, requests and job-related work.</li>
    <li>To keep your account secure and prevent misuse.</li>
    <li>To meet legal, tax and labour-law obligations.</li>
</ul>

<h4>3. Sharing</h4>
<p>Your information is used only by the company and its authorised HR, payroll and management staff.
We do not sell your data. It is shared with third parties only when the law requires it, or with
service providers who host our systems under a confidentiality agreement.</p>

<h4>4. Retention</h4>
<p>Attendance, payroll and expense records are kept for as long as labour and tax laws require,
even after your account is deleted. Other personal data is removed or anonymised when it is
no longer needed.</p>

<h4>5. Security</h4>
<p>Data is sent over encrypted connections (HTTPS). Access tokens expire automatically and can be
revoked by HR at any time.</p>

<h4>6. Your rights</h4>
<p>You may ask HR to see, correct or delete your personal data. You can request account deletion
directly from the app (Profile &gt; Delete Account).</p>

<h4>7. Changes to this policy</h4>
<p>We may update this policy. The date of the last update is shown in the app.</p>

<h4>8. Contact</h4>
<p>For any privacy question, use "Contact HR" in the app or contact the HR department of {company_name}.</p>
"""

DEFAULT_OT_RULES = """
<h3>Overtime (OT) Rules</h3>
<p>These rules follow the terms of your employment contract with {company_name}.
If anything here differs from your signed contract, the contract applies.</p>
<ol>
    <li>Overtime is time worked beyond your scheduled working hours for the day, as recorded by
        your check-in and check-out in the app.</li>
    <li>Overtime must be approved in advance by your reporting manager. Unapproved extra time is
        not paid as overtime.</li>
    <li>Work on a weekly off day or a public holiday counts as overtime only when your manager
        asked for it.</li>
    <li>Overtime is paid, or given as compensatory off, at the rate stated in your employment
        contract.</li>
    <li>Overtime is calculated from your attendance records. Missing check-ins or check-outs must be
        corrected through HR before the payroll cut-off date.</li>
    <li>Permission and break time is deducted from the hours worked that day.</li>
    <li>Total overtime may not exceed the limits set by your contract and by labour law.</li>
</ol>
"""

DEFAULT_ACCOUNT_DELETION = """
<h3>Account Deletion Instructions</h3>
<p>Users can delete their account directly from within the application by following these steps:</p>
<ol>
    <li>Open the application and sign in using your registered credentials.</li>
    <li>Set up your MPIN when prompted.</li>
    <li>After successful MPIN setup, you will be redirected to the Home screen.</li>
    <li>Tap the Profile icon located in the top-right corner of the Home screen.</li>
    <li>Scroll to the bottom of the Profile screen.</li>
    <li>Tap the <strong>Delete Account</strong> option.</li>
    <li>Follow the on-screen instructions to confirm and complete the account deletion process.</li>
</ol>
<p>Users can permanently delete their accounts directly from the application without contacting
customer support.</p>
"""

DEFAULT_TERMS_OF_USE = """
<h3>Terms of Use</h3>
<p>These terms apply to every employee of {company_name} who uses the employee mobile application.
By signing in, you agree to them.</p>
<ol>
    <li><strong>Personal use only.</strong> Your PIN, MPIN and password are personal. Do not share them or
        let anyone else use the app on your behalf. Tell HR at once if you think someone knows them.</li>
    <li><strong>Accurate records.</strong> Check-ins, leave, overtime, expenses and other requests must be
        true and complete. False or misleading entries are a disciplinary matter.</li>
    <li><strong>Approvals.</strong> A request sent from the app is not approved until your approver or HR
        approves it. Leave and overtime follow your employment contract and company policy.</li>
    <li><strong>Payslips and documents.</strong> Payslips and statements are confidential. Keep downloaded
        files safe and do not forward them to others.</li>
    <li><strong>Company property.</strong> Data in the app belongs to {company_name}. Do not copy, publish or
        misuse it.</li>
    <li><strong>Availability.</strong> The app may be unavailable during maintenance. Records in the company
        HR system are the official records.</li>
    <li><strong>Leaving the company.</strong> Your access ends when you leave {company_name} or when HR
        deletes your account.</li>
    <li><strong>Changes.</strong> {company_name} may update these terms. The date of the last update is
        shown in the app.</li>
</ol>
<p>For any question, use "Contact HR" in the app.</p>
"""

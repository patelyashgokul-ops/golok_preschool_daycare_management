# Preschool & Daycare Management System

Golok Technology · Odoo 20 Community · 20.0.1.0.0 · USD 99 · LGPL-3

**Release candidate for evaluation.** The acceptance criterion for T90 is pending. Production approval remains open.

One add-on connects enrolment, guardian permissions, room capacity, attendance, daily care, verified handover and monthly billing. Staff use the Odoo backend. There is no parent portal, overnight care, automatic proration or third-party integration.

## Install

Back up the database and filestore. Start in a disposable environment. Extract the ZIP into a configured add-ons directory, keeping the single folder `golok_preschool_daycare_management`. Confirm that `__manifest__.py` is directly inside it. Restart Odoo, enable developer mode, update the Apps list, search for Preschool & Daycare Management System and activate it.

Required modules are `base`, `contacts`, `mail`, `hr`, `account` and `web`. For PDF printing configure Odoo's PDF renderer. The test environment used wkhtmltopdf. Set up native accounting before issuing invoices.

## Upgrade

On a backed-up staging copy, stop the service, replace the module under the same technical name, restart and use Apps → Upgrade. For a command-line deployment with Odoo stopped, substitute your own configuration and staging database.

```text
python odoo-bin server -c CONFIG -d STAGING_DB -i golok_preschool_daycare_management --stop-after-init
python odoo-bin server -c CONFIG -d STAGING_DB -u golok_preschool_daycare_management --stop-after-init
```

Choose the first command for installation or the second for upgrade. Compare existing records, report permissions and open balances before resuming work. If validation fails, restore the previous code, database and matching filestore together.

## Documentation

- [English user guide](doc/USER_GUIDE.md)
- [ગુજરાતી સ્થાપન માર્ગદર્શિકા](doc/SETUP_GU.md)
- [Release notes](doc/RELEASE_NOTES.md)
- [Test summary](doc/TEST_SUMMARY.md)
- [License](LICENSE)

[Request a Demo](mailto:patelyash.gokul@gmail.com?subject=Preschool%20%26%20Daycare%20Management%20System%20-%20Demo%20Request)

-- Odoo.sh staging / development copies must never push to real employees' phones
DELETE FROM mech_fcm_credential;
DELETE FROM ir_config_parameter WHERE key = 'jwt_provider2.fcm_service_account';
UPDATE ir_config_parameter SET value = 'False' WHERE key = 'mech.fcm_enabled';
UPDATE mech_mobile_device SET active = false;

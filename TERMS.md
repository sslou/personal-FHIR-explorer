# Personal FHIR Explorer — Terms of Use and Privacy Policy

Effective December 17, 2026

Use this read-only viewer only for records you are authorized to access. You can approve or decline access in MyChart. The viewer cannot change your medical record.

Before signing in to the production server, review these terms. Check the confirmation box only if you agree. You can decline by leaving it unchecked and using the offline demo instead.

## Data access and use

Based on your selections and permissions, the viewer retrieves [records](README.md#selected-r4-apis) from your healthcare organization. These may include identifiers, demographics, insurance, diagnoses, medications, allergies, immunizations, tests, vital signs, assessments, social history, visits, procedures, orders, devices, care plans, care teams, goals, notes and attachments.

The viewer uses these records on your computer for viewing, searching, comparison and optional export. It does not send them to the developer or other third parties, sell them or use them for other purposes.

## Retention and controls

The viewer keeps records and the access token in memory. Sessions expire after one hour. Data may remain in memory until session cleanup or server shutdown.

Select **Disconnect** to clear the local connection and its records. To revoke authorization, use your healthcare organization’s connected app settings. Sign out of MyChart separately.

**Confirmed exports contain unencrypted health data and identifiers.** They remain on your computer after disconnecting. Anyone who can access the running local viewer can open them without signing in to MyChart. To remove or replace a copy, select **Confirm deletion** and **Delete this export** or delete the [local files](README.md#export-and-deletion). Retrieve and export updated records if needed. Backups and synced copies may remain.

## Disclaimer and limitation of liability

The viewer is provided as is, without express or implied warranties, including warranties of merchantability or fitness for a particular purpose. Records may be incomplete, outdated or displayed incorrectly. The viewer does not provide medical advice.

Use the viewer at your own risk. You are responsible for securing your device and protecting exported records. To the extent permitted by law, the author disclaims liability for damages arising from use of the viewer, including data loss, unauthorized disclosure and reliance on displayed information.

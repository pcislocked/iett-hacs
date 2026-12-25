# IETT Home Assistant Integration Privacy Policy and Data Protection Notice

**Last updated:** 20 December 2026  
**Scope:** the open-source pcislocked iett-hacs integration and Lovelace card

This notice explains how iett-hacs processes data in an independent Home Assistant installation. The integration is not an official IETT application and does not require the `iett-middle` or `iett.pcislocked.net` hosted service. This is general information, not legal advice or a claim of formal KVKK/GDPR certification.

## 1. Responsibility and contact

The Home Assistant administrator controls locally stored data in a self-hosted installation. pcislocked is not the controller for that installation's local Recorder, backups, or configuration. IETT, IBB, Mobiett, and other upstream endpoints may be independent controllers for access records in their own systems. For questions about the integration code or its notice, contact [legal@pcislocked.net](mailto:legal@pcislocked.net). This is a developer/legal contact, not the Home Assistant administrator's address.

## 2. Connection architecture

The integration can connect directly from the Home Assistant host to IETT SOAP, NTCAPI, IBB TKM, and related official transit endpoints. It does not connect to the hosted iett-middle API by default. Those upstream organizations may record requests according to their own IP, time, client, security, and retention policies.

## 3. Data stored in Home Assistant

- Configuration entries, selected stops/routes/vehicles, and integration options may be stored in Home Assistant's own storage.
- Live fleet, stop, and timetable responses are cached temporarily in the integration's Python memory. iett-hacs sends no telemetry to pcislocked.net.
- Which sensors are written to Home Assistant Recorder, and for how long, is controlled by the Home Assistant administrator.
- Home Assistant Home Zone coordinates or configured custom coordinates can be used locally for distance calculations. They are not sent to pcislocked.
- The Lovelace card uses the Home Assistant WebSocket API. `<iett-card>` does not directly request map tiles. If the Home Assistant UI or another card loads a map, that provider's notice applies.

## 4. Collection method and purpose

Requests are created by the configured refresh cycle, a card query, or the user-invoked `iett.refresh_fleet` action. Stop, route, and vehicle codes, request times, and failures may appear in the Home Assistant host's network or application logs. They are used to display transit data, diagnose failures, and protect upstream services. The integration does not create an account, advertising profile, analytics identity, or pcislocked user profile.

## 5. Retention and deletion

Temporary caches are held in RAM and may disappear when the integration restarts. Persistent configuration, Recorder history, and backups follow the Home Assistant administrator's settings. Remove the integration to remove its configuration entries, and use Home Assistant tools to delete Recorder history and backups. Upstream service log retention is outside this installation's control.

## 6. Sharing and international transfers

In normal operation, iett-hacs does not send data to pcislocked. Data is sent only to the upstream transit source needed to answer the selected request. Upstream providers may operate outside Türkiye or the EEA and set their own transfer safeguards. If you send a support email, information included in that email reaches the legal@pcislocked.net mailbox.

## 7. Children, security, and automated decisions

The integration is not an account or profiling service directed at children, and we do not knowingly request children's data. The Home Assistant administrator is responsible for secure network access, secret storage, and backups. The integration does not make legal or similarly significant automated decisions about users.

## 8. KVKK and GDPR rights

Your rights depend on which system holds the data. Requests about Home Assistant Recorder or local configuration should go to the administrator of that Home Assistant installation. Requests about IETT, IBB, Mobiett, or another upstream provider's records should go to that provider. For code, documentation, or support email directly received by pcislocked, contact legal@pcislocked.net. Where applicable, access, correction, erasure, restriction, objection, portability, and withdrawal of consent will be assessed.

## 9. Changes

We update this notice when the integration's connection architecture or applicable law changes. The date at the top is revised for material changes.

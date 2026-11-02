# Google Sheets Corrections Bridge

The native spreadsheet is `Ahsan OS Telemetry V2`. Projection tabs are protected; only columns A:G on `Corrections` accept user input.

## One-time Apps Script setup

1. Open the spreadsheet, then Extensions → Apps Script.
2. Replace the editor contents with `Code.gs` from this folder.
3. In Project Settings → Script Properties, add `AHSAN_CORE_URL` and `AHSAN_SHEETS_WEBHOOK_SECRET`.
4. Run `installAhsanCorrectionTrigger()` once and approve the requested spreadsheet/network permission.
5. Add one complete correction row. Status should move from blank to `submitted`, then to Core's result.

The trigger reads only the edited correction row, signs the request, and does not transmit unrelated sheet contents. An hourly Core reconciliation pass recovers missed edits. API status writes do not retrigger installable `onEdit` handlers.

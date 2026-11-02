const CORRECTIONS_SHEET = 'Corrections';
const FIRST_DATA_ROW = 5;

function installAhsanCorrectionTrigger() {
  const spreadsheet = SpreadsheetApp.getActive();
  ScriptApp.getProjectTriggers()
    .filter(trigger => trigger.getHandlerFunction() === 'pushAhsanCorrection')
    .forEach(trigger => ScriptApp.deleteTrigger(trigger));
  ScriptApp.newTrigger('pushAhsanCorrection')
    .forSpreadsheet(spreadsheet)
    .onEdit()
    .create();
}

function pushAhsanCorrection(event) {
  if (!event || !event.range) return;
  const sheet = event.range.getSheet();
  if (sheet.getName() !== CORRECTIONS_SHEET || event.range.getRow() < FIRST_DATA_ROW) return;

  const rowNumber = event.range.getRow();
  const row = sheet.getRange(rowNumber, 1, 1, 11).getValues()[0];
  const required = row.slice(1, 7);
  if (required.some(value => value === '' || value === null)) return;

  if (!row[0]) {
    row[0] = Utilities.getUuid();
    sheet.getRange(rowNumber, 1).setValue(row[0]);
  }

  const properties = PropertiesService.getScriptProperties();
  const coreUrl = properties.getProperty('AHSAN_CORE_URL');
  const secret = properties.getProperty('AHSAN_SHEETS_WEBHOOK_SECRET');
  if (!coreUrl || !secret) {
    sheet.getRange(rowNumber, 8, 1, 2).setValues([['error', 'Apps Script properties are not configured']]);
    return;
  }

  const payload = {
    correction_id: String(row[0]),
    target_record_id: String(row[1]),
    field: String(row[2]),
    new_value: row[3],
    reason: String(row[4]),
    effective_at: new Date(row[5]).toISOString(),
    revision: Number(row[6]),
  };
  const body = JSON.stringify(payload);
  const timestamp = String(Math.floor(Date.now() / 1000));
  const signatureBytes = Utilities.computeHmacSha256Signature(timestamp + '.' + body, secret);
  const signature = signatureBytes.map(value => ('0' + ((value < 0 ? value + 256 : value).toString(16))).slice(-2)).join('');

  sheet.getRange(rowNumber, 8).setValue('pending');
  sheet.getRange(rowNumber, 10).setValue(new Date());

  try {
    const response = UrlFetchApp.fetch(coreUrl.replace(/\/$/, '') + '/v1/ingest/sheets-correction', {
      method: 'post',
      contentType: 'application/json',
      payload: body,
      muteHttpExceptions: true,
      headers: {
        'X-Ahsan-Timestamp': timestamp,
        'X-Ahsan-Signature': 'sha256=' + signature,
      },
    });
    const result = JSON.parse(response.getContentText() || '{}');
    if (response.getResponseCode() >= 200 && response.getResponseCode() < 300) {
      sheet.getRange(rowNumber, 8, 1, 4).setValues([[
        result.status || 'processed',
        result.error || '',
        sheet.getRange(rowNumber, 10).getValue() || new Date(),
        new Date(),
      ]]);
    } else {
      sheet.getRange(rowNumber, 8, 1, 2).setValues([['error', 'Core rejected the correction']]);
    }
  } catch (error) {
    sheet.getRange(rowNumber, 8, 1, 2).setValues([['error', 'Delivery failed; hourly reconciliation will retry']]);
  }
}

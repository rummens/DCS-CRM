/**
 * Creates the "Container Platform – Interest" Google Form plus its linked response sheet,
 * with question titles matching googleForms.columns in chart/twenty-crm/values.yaml.
 *
 * How to run: script.google.com -> New project -> paste this file -> select createSignupForm -> Run
 * -> allow the permissions -> open View -> Logs (or Execution log) and copy the printed values.
 */
function createSignupForm() {
  const form = FormApp.create('Container Platform – Interest');
  form.setDescription('Tell us what you need from the container platform. We will get back to you.');
  form.setCollectEmail(false);          // email is a normal question: respondents need no Google account
  form.setLimitOneResponsePerUser(false);

  const email = form.addTextItem().setTitle('Email Address').setRequired(true);
  email.setValidation(FormApp.createTextValidation().requireTextIsEmail().build());
  form.addTextItem().setTitle('First name').setRequired(true);
  form.addTextItem().setTitle('Last name').setRequired(true);
  form.addTextItem().setTitle('Department').setRequired(true);
  form.addTextItem().setTitle('Cost center')
      .setHelpText('Optional. Helps us match you to existing platform tenants.');
  form.addParagraphTextItem().setTitle('What do you need?').setRequired(true)
      .setHelpText('Workloads, timeline, special requirements. No classified or export-controlled details.');

  const ss = SpreadsheetApp.create('Container Platform – Interest (responses)');
  form.setDestination(FormApp.DestinationType.SPREADSHEET, ss.getId());
  SpreadsheetApp.flush();

  const tab = SpreadsheetApp.openById(ss.getId()).getSheets().find(s => s.getFormUrl());
  const header = tab.getRange(1, 1, 1, tab.getLastColumn()).getValues()[0];

  Logger.log('Form (share this):  ' + form.getPublishedUrl());
  Logger.log('Form (edit):        ' + form.getEditUrl());
  Logger.log('Sheet URL:          ' + ss.getUrl());
  Logger.log('googleFormsSync.sheetId: ' + ss.getId());
  Logger.log('googleFormsSync.range:   ' + tab.getName());
  Logger.log('Header row:         ' + JSON.stringify(header));
  Logger.log('If the first header is not "Timestamp", set googleFormsSync.columns.timestamp to it.');
}

/**
 * Diagnoser phone log: the Google Form's Apps Script (PLAN §6.1).
 *
 * Two triggers, both installed by setup():
 * - onFormSubmit writes each response as JSON into the Drive folder that syncs
 *   to the data root's inbox/phone/, named <response_id>.json. `diagnoser import`
 *   turns it into events.
 * - refreshChoices runs hourly and fills the Profile, Item and Issue dropdowns from
 *   inbox/form_choices.json, which `diagnoser import` writes.
 *
 * No IDs live in this file. Set these script properties (Project Settings >
 * Script properties) instead:
 *   FORM_ID          the Form's ID
 *   PHONE_FOLDER_ID  the Drive folder ID of <data root>/inbox/phone
 *   INBOX_FOLDER_ID  the Drive folder ID of <data root>/inbox
 *
 * The Form must collect verified email addresses (Settings > Responses).
 * Trigger failures are mailed to the script's owner by Apps Script itself
 * (set the trigger's failure notifications to "Notify me immediately").
 */

var VERSION = 1;

// Question titles on the Form -> the answer keys `diagnoser import` reads.
var KEYS = {
  'What are you logging?': 'section',
  'Profile': 'profile',
  'Issue': 'issue',
  'Other issue (type it)': 'other_issue',
  'Severity (0-10)': 'severity',
  'Character': 'character',
  'Stiffness': 'stiffness',
  'Triggers': 'triggers',
  'What helped': 'helped',
  'Notes': 'notes',
  'When did it start?': 'onset',
  'Change': 'change',
  'Item': 'item',
  'Other item (type it)': 'other',
  'Dose amount': 'dose_amount',
  'Dose unit': 'dose_unit',
  'Frequency': 'frequency',
  'Date': 'date',
  'Reason': 'reason',
  'Stopped because of a side effect': 'side_effect'
};

// The section question's choices -> the section names import expects.
var SECTIONS = {
  'Check-in': 'checkin',
  'New issue': 'new_issue',
  'Medication change': 'med_change',
  'Confirm current list': 'confirm_list'
};

var CHANGES = { 'Start': 'start', 'Dose change': 'dose', 'Stop': 'stop' };

// The confirm section has one checkbox question per profile, "Current list (<profile>)",
// whose choices refreshChoices sets to that profile's current items.
var LIST_TITLE = /^Current list \(([a-z][a-z0-9_-]*)\)$/;
var EMPTY_LIST = '(nothing on the list)';

function props_() {
  var p = PropertiesService.getScriptProperties();
  var get = function (k) {
    var v = p.getProperty(k);
    if (!v) throw new Error('Script property ' + k + ' is not set');
    return v;
  };
  return { form: get('FORM_ID'), phone: get('PHONE_FOLDER_ID'), inbox: get('INBOX_FOLDER_ID') };
}

/** Run once by hand: installs both triggers. */
function setup() {
  var cfg = props_();
  ScriptApp.getProjectTriggers().forEach(function (t) { ScriptApp.deleteTrigger(t); });
  ScriptApp.newTrigger('onFormSubmit').forForm(FormApp.openById(cfg.form)).onFormSubmit().create();
  ScriptApp.newTrigger('refreshChoices').timeBased().everyHours(1).create();
  refreshChoices();
}

/** The installable onFormSubmit trigger: one JSON file per response. */
function onFormSubmit(e) {
  var cfg = props_();
  var r = e.response;
  var answers = {};
  var lists = {};
  r.getItemResponses().forEach(function (ir) {
    var title = ir.getItem().getTitle();
    var m = LIST_TITLE.exec(title);
    if (m) {
      lists[m[1]] = ir.getResponse();  // the names ticked on that profile's current list
      return;
    }
    var key = KEYS[title];
    if (!key) return;
    var v = ir.getResponse();
    if (key === 'section') v = SECTIONS[v] || v;
    if (key === 'change') v = CHANGES[v] || v;
    if (key === 'side_effect') v = (v === 'Yes');
    if (key === 'date' && v) v = String(v).slice(0, 10);  // date questions answer yyyy-mm-dd
    answers[key] = v;
  });
  var section = answers.section;
  var profile = answers.profile;
  delete answers.section;
  delete answers.profile;
  if (section === 'confirm_list' && lists.hasOwnProperty(profile)) {
    answers.confirmed_items = lists[profile] || [];
  }
  var body = {
    version: VERSION,
    response_id: r.getId(),
    submitted_at: r.getTimestamp().toISOString().replace(/\.\d+Z$/, 'Z'),
    email: r.getRespondentEmail(),
    section: section,
    profile: profile,
    answers: answers
  };
  var folder = DriveApp.getFolderById(cfg.phone);
  var name = body.response_id + '.json';
  if (folder.getFilesByName(name).hasNext()) return;  // a retried trigger: already written
  folder.createFile(name, JSON.stringify(body, null, 2), MimeType.PLAIN_TEXT);
}

/** Fills the Profile, Item and Issue dropdowns from inbox/form_choices.json. */
function refreshChoices() {
  var cfg = props_();
  var files = DriveApp.getFolderById(cfg.inbox).getFilesByName('form_choices.json');
  if (!files.hasNext()) return;
  var choices = JSON.parse(files.next().getBlob().getDataAsString());
  var form = FormApp.openById(cfg.form);
  var names = {};
  Object.keys(choices.items || {}).forEach(function (profile) {
    (choices.items[profile] || []).forEach(function (it) { names[it.name] = true; });
  });
  var issues = {};
  Object.keys(choices.issues || {}).forEach(function (profile) {
    (choices.issues[profile] || []).forEach(function (title) { issues[title] = true; });
  });
  form.getItems(FormApp.ItemType.LIST).forEach(function (item) {
    var list = item.asListItem();
    if (item.getTitle() === 'Profile' && choices.profiles && choices.profiles.length) {
      list.setChoiceValues(choices.profiles);
    }
    if (item.getTitle() === 'Item') {
      list.setChoiceValues(Object.keys(names).sort().concat(['Other (type it)']));
    }
    // The check-in's Issue dropdown (the new-issue section's Issue stays a text question). "Other (type it)"
    // sends the title typed in "Other issue (type it)", so a check-in can name an issue not on the list yet.
    if (item.getTitle() === 'Issue') {
      list.setChoiceValues(Object.keys(issues).sort().concat(['Other (type it)']));
    }
  });
  form.getItems(FormApp.ItemType.CHECKBOX).forEach(function (item) {
    var m = LIST_TITLE.exec(item.getTitle());
    if (!m) return;
    var current = ((choices.items || {})[m[1]] || []).map(function (it) { return it.name; });
    item.asCheckboxItem().setChoiceValues(current.length ? current : [EMPTY_LIST]);
  });
}

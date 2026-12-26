/**
 * Diagnoser phone log: the Google Form's Apps Script (PLAN §6.1).
 *
 * One Form per profile (owner, 1 Dec 2026), so each person's dropdowns list only
 * that profile's issues and items. One script serves them all; the Form a response
 * came from names its profile, so no Form asks for one.
 *
 * Two kinds of trigger, installed by setup():
 * - onFormSubmit, one per Form, writes each response as JSON into the Drive folder
 *   that syncs to the data root's inbox/phone/, named <response_id>.json.
 *   `diagnoser import` turns it into events.
 * - refreshChoices runs hourly and fills each Form's Item and Issue dropdowns and
 *   its "Current list" from inbox/form_choices.json, which `diagnoser import` writes.
 * setup() also retitles each Form's older check-in questions to the desktop Check-in
 * screen's wording, and makes "Morning stiffness (minutes)" required, a whole number
 * of minutes (owner, 1 Dec 2026), 0 for an issue that isn't a joint or muscle one.
 * refreshChoices fills the check-in's checkbox questions (character, triggers) with the
 * suggestions of the body systems of that profile's active issues, and the New issue
 * section's "What is it about?" with the body systems' labels
 * (src/diagnoser/history_form.py).
 * It also fills the check-in's optional "Warning signs" checkboxes with the page's own boxes and
 * help text (src/diagnoser/safety_rules.py). The Form can't show a warning: a rule reads the ticks
 * only when `diagnoser import` does.
 * addDiaries(), run by hand, adds a section for each of Diagnoser's diaries to each Form, from the same file
 * (src/diagnoser/diary_form.py). A diary's answers are sent under their questions' titles, so a new diary needs no
 * change here.
 * With the optional second file phone/Reminders.gs in the project, and only then, refreshChoices ends by
 * sending the check-in reminder that file describes. Without it this script can't send mail.
 *
 * No IDs live in these files. Set these script properties (Project Settings >
 * Script properties) instead:
 *   FORMS            a JSON object, profile token -> that profile's Form ID,
 *                    for example {"pa": "<form id>", "pb": "<form id>"}
 *   PHONE_FOLDER_ID  the Drive folder ID of <data root>/inbox/phone
 *   INBOX_FOLDER_ID  the Drive folder ID of <data root>/inbox
 *
 * Each Form must collect verified email addresses (Settings > Responses).
 * Trigger failures are mailed to the script's owner by Apps Script itself
 * (set the trigger's failure notifications to "Notify me immediately").
 */

var VERSION = 1;

var PROFILE = /^[a-z][a-z0-9_-]*$/;
var STIFFNESS = 'Morning stiffness (minutes)';
var WARNING_SIGNS = 'Warning signs';
var BODY_SYSTEM = 'What is it about?';
var BODY_SYSTEM_BEFORE = 'Which part of the body is it about?';  // the title until 10 Dec 2026

// Question titles on the Form -> the answer keys `diagnoser import` reads. The check-in's titles
// are the desktop Check-in screen's own (src/diagnoser/checkin_form.py; a test keeps them equal).
var KEYS = {
  'What are you logging?': 'section',
  'Your quick note': 'note',
  'Issue': 'issue',
  'Other issue (type it)': 'other_issue',
  'How bad is it right now? (0–10)': 'severity',
  'What does it feel like? (character)': 'character',
  'Warning signs': 'signs',  // the ticked labels, as a list: some hold a comma, so they are never joined
  'Morning stiffness (minutes)': 'stiffness',
  'What seemed to trigger or worsen it?': 'triggers',
  'What helped?': 'helped',
  'What is harder to do?': 'function_note',
  'What did you try for it?': 'treatment',
  'Other notes': 'notes',
  // Older titles, so a Form not yet retitled by setup() still imports.
  'Severity (0-10)': 'severity',
  'Character': 'character',
  'Stiffness (minutes)': 'stiffness',
  'Stiffness': 'stiffness',  // the title before the question became minutes
  'Triggers': 'triggers',
  'What helped': 'helped',
  'Notes': 'notes',
  'When did it start?': 'onset',
  'What is it about?': 'body_system',
  'Which part of the body is it about?': 'body_system',  // BODY_SYSTEM_BEFORE
  'Where exactly?': 'body_site',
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
  'Confirm current list': 'confirm_list',
  'Quick note': 'quick_note'  // one line; the page drafts a check-in from it for the owner to confirm
};

var SECTION_TITLE = 'What are you logging?';

var CHANGES = { 'Start': 'start', 'Dose change': 'dose', 'Stop': 'stop' };

// setup() retitles a check-in question from its older title to the desktop's. "Notes" is left
// alone: the New issue section has a question of that title too.
var RETITLE = {
  'Severity (0-10)': 'How bad is it right now? (0–10)',
  'Character': 'What does it feel like? (character)',
  'Stiffness (minutes)': 'Morning stiffness (minutes)',
  'Stiffness': 'Morning stiffness (minutes)',
  'Triggers': 'What seemed to trigger or worsen it?',
  'What helped': 'What helped?'
};

// Checkbox answers that import as one text, the ticked choices joined as the desktop chips write them.
var JOINED = { character: true, triggers: true };

// The confirm section's checkbox question, whose choices refreshChoices sets to the Form's
// profile's current items.
var LIST_TITLE = 'Current list';
var EMPTY_LIST = '(nothing on the list)';

function props_() {
  var p = PropertiesService.getScriptProperties();
  var get = function (k) {
    var v = p.getProperty(k);
    if (!v) throw new Error('Script property ' + k + ' is not set');
    return v;
  };
  var forms = JSON.parse(get('FORMS'));
  if (!forms || typeof forms !== 'object' || Array.isArray(forms)) {
    throw new Error('Script property FORMS is not a JSON object of profile -> Form ID');
  }
  Object.keys(forms).forEach(function (profile) {
    if (!PROFILE.test(profile) || typeof forms[profile] !== 'string' || !forms[profile]) {
      throw new Error('Script property FORMS has a bad entry; keys are profile tokens, values Form IDs');
    }
  });
  return { forms: forms, phone: get('PHONE_FOLDER_ID'), inbox: get('INBOX_FOLDER_ID') };
}

/** The profile whose Form has this ID, or null. */
function profileOf_(cfg, formId) {
  var hit = null;
  Object.keys(cfg.forms).forEach(function (profile) {
    if (cfg.forms[profile] === formId) hit = profile;
  });
  return hit;
}

/** Makes the Form's stiffness question required: a whole number of minutes, up to four digits
 * (`diagnoser import` refuses anything else). */
function requireStiffness_(form) {
  form.getItems(FormApp.ItemType.TEXT).forEach(function (item) {
    if (item.getTitle() !== STIFFNESS) return;
    var rule = FormApp.createTextValidation()
      .setHelpText('A whole number of minutes; 0 if none, or if this isn\'t a joint or muscle issue')
      .requireTextMatchesPattern('\\d{1,4}')
      .build();
    item.asTextItem().setRequired(true).setValidation(rule);
  });
}

/** Retitles the Form's older check-in questions to the desktop Check-in screen's wording. */
function retitle_(form) {
  form.getItems().forEach(function (item) {
    var title = RETITLE[item.getTitle()];
    if (title) item.setTitle(title);
  });
}

/** Run by hand once, and again after adding a Form to FORMS: installs the triggers. */
function setup() {
  var cfg = props_();
  ScriptApp.getProjectTriggers().forEach(function (t) { ScriptApp.deleteTrigger(t); });
  Object.keys(cfg.forms).forEach(function (profile) {
    var form = FormApp.openById(cfg.forms[profile]);
    ScriptApp.newTrigger('onFormSubmit').forForm(form).onFormSubmit().create();
    retitle_(form);
    requireStiffness_(form);
  });
  ScriptApp.newTrigger('refreshChoices').timeBased().everyHours(1).create();
  refreshChoices();
}

/** Run by hand to put the diaries on the Forms, and again when Diagnoser has a new one or new wording: adds each diary's
 * section, its questions and its choice under "What are you logging?". It finds what is already there by title, so running
 * it again, or after a run that stopped halfway, adds nothing twice. The script property DIARIES, such as "pa, pb", names
 * the profiles whose Forms get them. */
function addDiaries() {
  var cfg = props_();
  var wanted = String(PropertiesService.getScriptProperties().getProperty('DIARIES') || '').split(',')
    .map(function (p) { return p.trim(); }).filter(String);
  if (!wanted.length) throw new Error('Script property DIARIES is not set. Name the profiles whose Forms get the diaries, such as pa, pb');
  wanted.forEach(function (profile) {
    if (!cfg.forms.hasOwnProperty(profile)) throw new Error('DIARIES names ' + profile + ', which has no Form in the FORMS script property');
  });
  var files = DriveApp.getFolderById(cfg.inbox).getFilesByName('form_choices.json');
  var diaries = files.hasNext() ? JSON.parse(files.next().getBlob().getDataAsString()).diaries : null;
  if (!diaries || !diaries.length) {
    throw new Error('form_choices.json holds no diaries yet. Update Diagnoser, run an import, wait for Drive to sync, then run this again');
  }
  wanted.forEach(function (profile) {
    var form = FormApp.openById(cfg.forms[profile]);
    var first = titled_(form, SECTION_TITLE);
    if (!first) throw new Error('The Form of ' + profile + ' has no question titled ' + SECTION_TITLE);
    var pages = diaries.map(function (diary) { return diarySection_(form, diary); });
    var list = first.asMultipleChoiceItem();
    // Made afresh each time, so a choice whose section was deleted and made again leads to the new one.
    var names = diaries.map(function (diary) { return diary.choice; });
    var others = list.getChoices().filter(function (c) { return names.indexOf(c.getValue()) < 0; });
    list.setChoices(others.concat(diaries.map(function (diary, n) { return list.createChoice(diary.choice, pages[n]); })));
  });
}

/** The Form's first item with this title, or null. */
function titled_(form, title) {
  return form.getItems().filter(function (item) { return item.getTitle() === title; })[0] || null;
}

/** The diary's section, made or brought up to date. The section before a new one ends the Form, so no other choice runs on into it. */
function diarySection_(form, diary) {
  var pages = form.getItems(FormApp.ItemType.PAGE_BREAK).filter(function (item) { return item.getTitle() === diary.choice; });
  var page = pages.length ? pages[0].asPageBreakItem()
    : form.addPageBreakItem().setTitle(diary.choice).setGoToPage(FormApp.PageNavigationType.SUBMIT);
  page.setHelpText(diary.help || '');
  var at = page.getIndex();
  diary.questions.forEach(function (q) {
    var old = titled_(form, q.title);
    var item = diaryQuestion_(form, old, q);
    if (old) {
      at = Math.max(at, item.getIndex());
      return;
    }
    at += 1;
    if (item.getIndex() !== at) form.moveItem(item.getIndex(), at);
  });
  return page;
}

/** One diary question, added or (old) set again to the definition's words. None is ever required, and none has an "Other". */
function diaryQuestion_(form, old, q) {
  var item;
  if (q.type === 'date') {
    item = old ? old.asDateItem() : form.addDateItem();
  } else if (q.type === 'time') {
    item = old ? old.asTimeItem() : form.addTimeItem();
  } else if (q.type === 'ticks') {
    item = (old ? old.asCheckboxItem() : form.addCheckboxItem()).setChoiceValues(q.choices).showOtherOption(false);
  } else if (q.type === 'choice') {
    item = (old ? old.asMultipleChoiceItem() : form.addMultipleChoiceItem()).setChoiceValues(q.choices).showOtherOption(false);
  } else if (q.type === 'scale') {
    item = (old ? old.asScaleItem() : form.addScaleItem()).setBounds(q.low, q.high);
  } else {
    item = old ? old.asTextItem() : form.addTextItem();
    var rule = FormApp.createTextValidation();
    item.setValidation((q.type === 'number' ? rule.requireNumberBetween(q.low, q.high)
      : rule.requireTextLengthLessThanOrEqualTo(q.longest)).build());
  }
  return item.setTitle(q.title).setHelpText(q.help || '').setRequired(false);
}

/** The installable onFormSubmit trigger: one JSON file per response. */
function onFormSubmit(e) {
  var cfg = props_();
  var r = e.response;
  var profile = profileOf_(cfg, e.source.getId());
  if (!profile) throw new Error('A response came from a Form that is not in the FORMS script property');
  var answers = {};
  var others = {};  // answers to titles that aren't in KEYS: a diary's
  var ticked = null;
  r.getItemResponses().forEach(function (ir) {
    var title = ir.getItem().getTitle();
    if (title === LIST_TITLE) {
      ticked = ir.getResponse();  // the names ticked on the profile's current list
      return;
    }
    var key = KEYS[title];
    var v = ir.getResponse();
    if (!key) {
      others[title] = v;
      return;
    }
    if (key === 'section') v = SECTIONS[v] || v;
    if (key === 'change') v = CHANGES[v] || v;
    if (key === 'side_effect') v = (v === 'Yes');
    if (JOINED[key] && Array.isArray(v)) v = v.join(', ');
    if (key === 'date' && v) v = String(v).slice(0, 10);  // date questions answer yyyy-mm-dd
    answers[key] = v;
  });
  var section = answers.section;
  delete answers.section;
  // A choice that isn't in SECTIONS is a diary's: `diagnoser import` finds the diary by the choice and its answers by title.
  if (Object.keys(SECTIONS).every(function (c) { return SECTIONS[c] !== section; })) answers = others;
  if (section === 'confirm_list' && ticked !== null) {
    answers.confirmed_items = ticked || [];
  }
  var body = {
    version: VERSION,
    response_id: r.getId(),
    submitted_at: r.getTimestamp().toISOString().replace(/\.\d+Z$/, 'Z'),
    // the day a Date left empty means (Project Settings > Time zone)
    local_date: Utilities.formatDate(r.getTimestamp(), Session.getScriptTimeZone(), 'yyyy-MM-dd'),
    // the time an entry in a diary without one means
    local_time: Utilities.formatDate(r.getTimestamp(), Session.getScriptTimeZone(), 'HH:mm'),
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

/** The hourly timer: fills the Forms, then sends the check-in reminder if phone/Reminders.gs is there and one is due.
 * The Forms come first, so a mail that fails never keeps them from being filled; nor does a Form that can't be filled
 * keep the mail from being sent. Either still fails the run, so Google reports it. */
function refreshChoices() {
  var cfg = props_();
  var files = DriveApp.getFolderById(cfg.inbox).getFilesByName('form_choices.json');
  var choices = files.hasNext() ? JSON.parse(files.next().getBlob().getDataAsString()) : null;
  try {
    if (choices) fillForms_(cfg, choices);
  } finally {
    if (typeof sendReminder_ === 'function') sendReminder_(cfg, choices);
  }
}

/** Fills each Form's Item and Issue dropdowns and its "Current list" from form_choices.json. */
function fillForms_(cfg, choices) {
  Object.keys(cfg.forms).forEach(function (profile) {
    var form = FormApp.openById(cfg.forms[profile]);
    var items = ((choices.items || {})[profile] || []).map(function (it) { return it.name; });
    var issues = ((choices.issues || {})[profile] || []).slice();
    form.getItems(FormApp.ItemType.LIST).forEach(function (item) {
      var list = item.asListItem();
      if (item.getTitle() === 'Item') {
        list.setChoiceValues(items.slice().sort().concat(['Other (type it)']));
      }
      // The check-in's Issue dropdown (the new-issue section's Issue stays a text question). "Other (type it)"
      // sends the title typed in "Other issue (type it)", so a check-in can name an issue not on the list yet.
      if (item.getTitle() === 'Issue') {
        list.setChoiceValues(issues.sort().concat(['Other (type it)']));
      }
    });
    // The New issue section's body system: the desktop's list, in its order.
    var systems = choices.body_systems || [];
    form.getItems(FormApp.ItemType.MULTIPLE_CHOICE).forEach(function (item) {
      if ((item.getTitle() === BODY_SYSTEM || item.getTitle() === BODY_SYSTEM_BEFORE) && systems.length) item.asMultipleChoiceItem().setChoiceValues(systems);
    });
    // The check-in's checkbox questions take the suggestions of this profile's issues' body systems (the
    // joint-and-tendon ones when it has none listed); "Other" stays for anything else.
    var checkin = choices.checkin || {};
    var signs = checkin.signs || {};  // none in a file that an older Diagnoser wrote: the question is left as it is
    var mine = (checkin.profiles || {})[profile] || checkin.choices || {};
    var byTitle = {};
    Object.keys(mine).forEach(function (key) {
      var label = (checkin.labels || {})[key];
      if (label) byTitle[label] = mine[key];
    });
    form.getItems(FormApp.ItemType.CHECKBOX).forEach(function (item) {
      var title = item.getTitle();
      if (title === LIST_TITLE) {
        item.asCheckboxItem().setChoiceValues(items.length ? items : [EMPTY_LIST]);
      } else if (title === WARNING_SIGNS) {
        // Never required and with no "Other": nothing ticked is an answer left out, and typed words trip no rule.
        if (signs.choices && signs.choices.length) {
          item.asCheckboxItem().setChoiceValues(signs.choices).showOtherOption(false).setRequired(false).setHelpText(signs.help);
        }
      } else if (byTitle[title] && byTitle[title].length) {
        item.asCheckboxItem().setChoiceValues(byTitle[title]).showOtherOption(true);
      }
    });
  });
}

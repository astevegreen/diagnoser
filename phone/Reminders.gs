/**
 * Diagnoser phone log, optional second file: one generic check-in reminder by mail (PLAN §6.1).
 *
 * Add this file beside Code.gs only if you want the reminder. It is a file of its own because Google works out what a
 * script may do from the code in it: a script without this file is never asked for permission to send mail, and
 * keeps importing answers and filling the Forms as before.
 *
 * 14 days after a medicine is started (owner, 23 Dec 2026), refreshChoices sends one mail that says "Time for a quick
 * check-in" and nothing else: no medicine, issue, person or date.
 *
 * It is off until the script property REMINDERS names whose starts to remind about: one or more of the profile
 * tokens in FORMS, such as pa or pa, pb. Pasting code never changes a property. Delete REMINDERS to turn it off.
 *
 * - The mail goes only to the Google account the script runs as, the one that ran setup(), whoever the start
 *   belongs to. The address is asked of Google each time; none is typed here or read from a file.
 * - The days come from inbox/form_choices.json (`reminders`, written by Diagnoser: days only) and from the phone's own
 *   starts still in inbox/phone. An import moves such a start out of that folder, and from then on it is Diagnoser's
 *   list that counts.
 * - Only a day that is today counts, from 9 in the morning, so a day gone by never sends. REMINDER_LAST_DAY, which the script
 *   keeps itself, holds the last day a mail was sent: one mail a day at most, however many starts fall on it and
 *   however often the timer runs. The day is marked before the mail is sent, so a mail that fails isn't tried
 *   again: Google reports the failed run instead.
 */

var REMINDER_TEXT = 'Time for a quick check-in';  // the whole mail: its subject and its body
var REMINDER_DAYS = 14;
var REMINDER_FROM_HOUR = 9;
var REMINDER_OTHER = 'other (type it)';

/** The profile tokens REMINDERS names, those with a Form only; none when it isn't set. */
function reminderProfiles_(cfg) {
  var set = PropertiesService.getScriptProperties().getProperty('REMINDERS') || '';
  return set.split(',').map(function (t) { return t.trim(); }).filter(function (t) {
    return Object.prototype.hasOwnProperty.call(cfg.forms, t);
  });
}

/** yyyy-mm-dd, some days on; '' when it isn't a day. */
function addDays_(day, days) {
  var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(day));
  return m ? new Date(Date.UTC(+m[1], m[2] - 1, +m[3] + days)).toISOString().slice(0, 10) : '';
}

/** The medication changes still waiting in inbox/phone, of these profiles: {profile, change, name, day, sent}. */
function waitingChanges_(cfg, profiles) {
  var out = [];
  var files = DriveApp.getFolderById(cfg.phone).getFiles();
  while (files.hasNext()) {
    var file = files.next();
    var body;
    try {
      if (file.isTrashed()) continue;  // imported: Drive may keep the old copy in the bin, still under this folder
      body = JSON.parse(file.getBlob().getDataAsString());
    } catch (err) {
      continue;  // not a response, or taken away by an import just now
    }
    if (!body || body.section !== 'med_change' || profiles.indexOf(body.profile) < 0) continue;
    var a = body.answers || {};
    var fold = function (v) { return String(v || '').trim().replace(/\s+/g, ' ').toLowerCase(); };
    out.push({
      profile: body.profile, change: a.change, name: fold(a.item) === REMINDER_OTHER ? fold(a.other) : fold(a.item),
      day: String(a.date || body.local_date || body.submitted_at).slice(0, 10), sent: String(body.submitted_at)
    });
  }
  return out;
}

/** Whether a reminder falls on this day for one of these profiles. */
function reminderDue_(cfg, choices, profiles, today) {
  var listed = profiles.some(function (p) { return (((choices || {}).reminders || {})[p] || []).indexOf(today) >= 0; });
  if (listed) return true;
  var waiting = waitingChanges_(cfg, profiles);
  return waiting.some(function (start) {
    if (start.change !== 'start' || addDays_(start.day, REMINDER_DAYS) !== today) return false;
    return !waiting.some(function (stop) {  // stopped since, on the phone too
      return stop.change === 'stop' && stop.profile === start.profile && stop.name === start.name &&
        stop.sent >= start.sent && stop.day <= today;
    });
  });
}

/** Sends the mail to the account this script runs as, and to nobody else. */
function mailReminder_() {
  var owner = DriveApp.getRootFolder().getOwner();  // its own My Drive: needs no permission beyond the Drive one it has
  var to = owner && owner.getEmail();
  if (!to) throw new Error('Google did not give this account\'s own address, so no reminder was sent');
  MailApp.sendEmail(to, REMINDER_TEXT, REMINDER_TEXT + '.');
}

/** Called by refreshChoices, after the Forms are filled. `choices` is form_choices.json, or null when there is none. */
function sendReminder_(cfg, choices) {
  var profiles = reminderProfiles_(cfg);
  if (!profiles.length) return;
  var now = new Date();
  var zone = Session.getScriptTimeZone();
  if (Number(Utilities.formatDate(now, zone, 'H')) < REMINDER_FROM_HOUR) return;
  var today = Utilities.formatDate(now, zone, 'yyyy-MM-dd');
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) return;  // another run is on it
  try {
    var store = PropertiesService.getScriptProperties();
    if (store.getProperty('REMINDER_LAST_DAY') === today || !reminderDue_(cfg, choices, profiles, today)) return;
    store.setProperty('REMINDER_LAST_DAY', today);
    mailReminder_();
  } finally {
    lock.releaseLock();
  }
}

/** Run by hand to turn the reminder on: Google asks for the permission, then the mail is sent once, now, as a test. */
function testReminder() {
  if (typeof fillForms_ !== 'function') throw new Error('Replace Code.gs with the repo\'s newer one first: this one never sends the reminder');
  var cfg = props_();
  var set = (PropertiesService.getScriptProperties().getProperty('REMINDERS') || '').split(',');
  if (reminderProfiles_(cfg).length !== set.length) {
    throw new Error('Set the script property REMINDERS to one or more of the profile tokens in FORMS, such as pa');
  }
  mailReminder_();
}

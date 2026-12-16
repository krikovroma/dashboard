/**
 * Telegram-уведомления о поступлениях из листа «Банк» «Технической таблицы для дашбордов».
 * Работает в Google Apps Script (серверы США — api.telegram.org доступен без блокировок, 0 ₽).
 *
 * Настройки хранятся в Свойствах скрипта (Project Settings -> Script Properties), НЕ в коде:
 *   TG_BOT_TOKEN    — токен бота Контробот
 *   TG_CHAT_ID      — ID группы (-100...)
 *   TG_THREAD_ID    — ID топика «Болталка» (93)
 *   TG_NOTIFY_SINCE — дата отсечки YYYY-MM-DD (например, 2026-12-16)
 */

function checkAndNotifyTelegram() {
  const props = PropertiesService.getScriptProperties();
  const since = (props.getProperty('TG_NOTIFY_SINCE') || '2026-12-16').trim();
  return _runNotify({ mode: 'since', since: since });
}

function replayDate20261209() {
  return _runNotify({ mode: 'exact', exactDate: '2026-12-09' });
}

function _runNotify(opts) {
  const props = PropertiesService.getScriptProperties();
  const token = (props.getProperty('TG_BOT_TOKEN') || '').trim();
  const chatId = (props.getProperty('TG_CHAT_ID') || '').trim();
  const threadIdRaw = (props.getProperty('TG_THREAD_ID') || '').trim();
  const threadId = threadIdRaw ? Number(threadIdRaw) : null;
  if (!token || !chatId) {
    throw new Error('Задайте TG_BOT_TOKEN и TG_CHAT_ID в Свойствах скрипта');
  }

  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const bankSheet = ss.getSheetByName('Банк');
  const clientsSheet = ss.getSheetByName('Клиенты');
  if (!bankSheet || !clientsSheet) {
    throw new Error('Не найдены листы «Банк» или «Клиенты»');
  }

  const clientValues = clientsSheet.getDataRange().getValues();
  const managersByInn = {};
  const managersByName = {};
  for (let i = 1; i < clientValues.length; i++) {
    const inn = String(clientValues[i][0] || '').trim();
    const name = String(clientValues[i][1] || '').trim();
    const mgr = String(clientValues[i][2] || '').trim();
    if (inn && mgr) managersByInn[inn] = mgr;
    if (name && mgr && !managersByName[name]) managersByName[name] = mgr;
  }

  const bankValues = bankSheet.getDataRange().getValues();
  const payments = [];
  for (let i = 1; i < bankValues.length; i++) {
    const r = bankValues[i];
    const iso = _toIsoDate(r[0]);
    const amount = _toAmount(r[1]);
    if (!iso || amount <= 0) continue;
    payments.push({
      date: iso,
      amount: amount,
      inn: String(r[2] || '').trim(),
      payer: String(r[3] || '').trim(),
      purpose: String(r[4] || '').trim(),
      id: String(r[5] || '').trim(),
    });
  }

  const sentList = _loadSentIds(props);
  const sentSet = new Set(sentList);

  const targets = payments.filter(p => {
    if (!p.id || sentSet.has(p.id)) return false;
    if (opts.mode === 'exact') {
      if (p.date !== opts.exactDate) return false;
    } else {
      if (p.date < opts.since) return false;
    }
    const mgr = _lookupManager(p, managersByInn, managersByName);
    if (/^исключить/i.test(mgr)) return false;
    return true;
  });

  let sentCount = 0;
  for (const p of targets) {
    const mgr = _lookupManager(p, managersByInn, managersByName);
    const ym = p.date.slice(0, 7);
    const monthTotal = _calcMonthTotal(payments, ym, managersByInn, managersByName);
    const text = _buildMessage(p, mgr, monthTotal);
    _sendTelegram(token, chatId, threadId, text);
    sentSet.add(p.id);
    sentList.push(p.id);
    sentCount++;
    props.setProperty('TG_SENT_IDS', JSON.stringify(sentList.slice(-1000)));
  }

  Logger.log('Отправлено уведомлений: ' + sentCount);
  return sentCount;
}

function _lookupManager(p, byInn, byName) {
  if (p.inn && byInn[p.inn]) return byInn[p.inn];
  if (p.payer && byName[p.payer]) return byName[p.payer];
  return '';
}

function _calcMonthTotal(payments, ym, byInn, byName) {
  let sum = 0;
  for (const p of payments) {
    if (p.date.slice(0, 7) !== ym) continue;
    const mgr = _lookupManager(p, byInn, byName);
    if (/^исключить/i.test(mgr)) continue;
    sum += p.amount;
  }
  return sum;
}

function _buildMessage(p, manager, monthTotal) {
  const parts = p.date.split('-');
  const dtStr = parts[2] + '.' + parts[1] + '.' + parts[0];
  const lines = [
    '💰 Поступление',
    'Сумма: ' + _fmtMoney(p.amount),
    'Клиент: ' + p.payer,
    'Менеджер: ' + (manager || 'не назначен'),
    'Дата: ' + dtStr,
  ];
  if (p.purpose) {
    lines.push('Назначение: ' + p.purpose.slice(0, 300));
  }
  lines.push('За месяц: ' + _fmtMoney(monthTotal));
  return lines.join('\n');
}

function _fmtMoney(x) {
  const fixed = Number(x).toFixed(2);
  const parts = fixed.split('.');
  const intPart = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ' ');
  return intPart + ',' + parts[1] + ' ₽';
}

function _toIsoDate(val) {
  if (val instanceof Date && !isNaN(val.getTime())) {
    return Utilities.formatDate(val, 'Europe/Moscow', 'yyyy-MM-dd');
  }
  const s = String(val || '').trim();
  const m1 = s.match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (m1) return m1[1] + '-' + m1[2] + '-' + m1[3];
  const m2 = s.match(/^(\d{2})\.(\d{2})\.(\d{4})/);
  if (m2) return m2[3] + '-' + m2[2] + '-' + m2[1];
  return '';
}

function _toAmount(val) {
  if (typeof val === 'number') return val;
  const s = String(val || '').replace(/\s+/g, '').replace(',', '.');
  const n = parseFloat(s);
  return isNaN(n) ? 0 : n;
}

function _loadSentIds(props) {
  try {
    const raw = props.getProperty('TG_SENT_IDS') || '[]';
    const arr = JSON.parse(raw);
    return Array.isArray(arr) ? arr.map(x => String(x).trim()).filter(Boolean) : [];
  } catch (e) {
    return [];
  }
}

function _sendTelegram(token, chatId, threadId, text) {
  const payload = { chat_id: chatId, text: text };
  if (threadId) payload.message_thread_id = threadId;
  const resp = UrlFetchApp.fetch('https://api.telegram.org/bot' + token + '/sendMessage', {
    method: 'post',
    contentType: 'application/json',
    payload: JSON.stringify(payload),
    muteHttpExceptions: true,
  });
  const code = resp.getResponseCode();
  const body = resp.getContentText();
  if (code !== 200) {
    throw new Error('Telegram HTTP ' + code + ': ' + body);
  }
}

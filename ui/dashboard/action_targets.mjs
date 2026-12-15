// Keep the form feedback aligned with app/action_targets.py. Python checks again on execution.
export function isWebUrl(value) {
  if (typeof value !== 'string' || value.length > 2048 || /[\s\x00-\x1f\x7f\\<>"]/.test(value)) return false;
  const authority = /^https?:\/\/([^/?#]+)/i.exec(value)?.[1];
  if (!authority || /[@%]|:$/.test(authority)) return false;
  try {
    const url = new URL(value);
    return Boolean(url.hostname) && url.port !== '0';
  } catch {
    return false;
  }
}

export function isExecutablePath(value, { systemApps = false } = {}) {
  if (typeof value !== 'string' || value.length > 1024) return false;
  if (systemApps && /^(notepad|calc|mspaint)\.exe$/i.test(value)) return true;
  if (!/^[a-z]:[\\/].+\.exe$/i.test(value) || /[\x00-\x1f\x7f:*?"<>|&^%;\x60]|\.exe\s/i.test(value.slice(2))
    || (systemApps && value.includes('!'))) return false;
  const parts = value.slice(3).split(/[\\/]/);
  return parts.at(-1).length > 4 && parts.every((part) => part && !/[. ]$/.test(part)
    && !/^(?:aux|con|prn|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(part));
}

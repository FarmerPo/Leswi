// Neutral text badges for every provider; no brand logos or runtime image downloads.
// Display conventions: BRAND_ASSETS.md.
const Brands = (() => {
  const text = { gpt: 'GP', codex: 'CO', deepseek: 'DS', openrouter: 'OR', claude: 'CL', gemini: 'GE', grok: 'GR', kimi: 'KI', qwen: 'QW', zhipu: '智谱', ollama: 'OL' };
  const initials = id => `<span class="brand-mark brand-initials" aria-hidden="true" data-i18n-skip>${text[id]}</span>`;
  const line = (color, width = 1.8) => `fill="none" stroke="${color}" stroke-width="${width}" stroke-linecap="round" stroke-linejoin="round"`;
  const generic = () => `<svg class="brand-mark" viewBox="0 0 24 24" aria-hidden="true"><rect width="24" height="24" rx="6" fill="#2a2a2d"/><path d="M8.5 8 5 12l3.5 4M15.5 8 19 12l-3.5 4M13.2 6.5l-2.4 11" ${line('#c9c6bf', 1.7)}/></svg>`;
  const add = () => `<svg class="brand-mark" viewBox="0 0 24 24" aria-hidden="true"><rect x=".75" y=".75" width="22.5" height="22.5" rx="6" fill="none" stroke="currentColor" stroke-opacity=".45" stroke-dasharray="3 2.4"/><path d="M12 7.5v9M7.5 12h9" ${line('currentColor', 1.8)}/></svg>`;
  const alias = { openai: 'gpt', anthropic: 'claude', custom: 'api' };
  const own = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);
  return { mark(id) {
    id = own(alias, id) ? alias[id] : id;
    if (own(text, id)) return initials(id);
    return id === 'add' ? add() : generic();
  } };
})();

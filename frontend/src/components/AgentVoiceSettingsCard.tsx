import { useEffect, useRef, useState } from "react";
import { Check, Play, Save, Store, Volume2 } from "lucide-react";
import {
  fetchAgentSettings,
  fetchRetailers,
  previewAgentVoice,
  updateAgentSettings,
  updateRetailerLanguage,
} from "../api/client";
import type {
  AgentSettings,
  LanguageOption,
  Retailer,
  VoiceOption,
} from "../types/voiceorder";

const LOCKED_LANGS = [
  { code: "te-IN", label: "Telugu (తెలుగు)" },
  { code: "hi-IN", label: "Hindi / Hinglish (हिन्दी)" },
  { code: "en-IN", label: "English (India)" },
] as const;

const DEFAULT_LANG_VOICES: Record<string, string> = {
  "te-IN": "kavitha_te_conversation",
  "hi-IN": "shubh_enhi_ads",
  "en-IN": "ishita_en_customer",
};

const DEFAULT_CUSTOM_GREETINGS: Record<string, string> = {
  "te-IN": "",
  "hi-IN": "",
  "en-IN": "",
};

export function AgentVoiceSettingsCard() {
  const [settings, setSettings] = useState<AgentSettings | null>(null);
  const [languages, setLanguages] = useState<LanguageOption[]>([]);
  const [voices, setVoices] = useState<VoiceOption[]>([]);
  const [retailers, setRetailers] = useState<Retailer[]>([]);
  const [saving, setSaving] = useState(false);
  const [savedBanner, setSavedBanner] = useState(false);
  const [previewLangBusy, setPreviewLangBusy] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  useEffect(() => {
    fetchAgentSettings()
      .then((res) => {
        setSettings({
          ...res.settings,
          language_voices: {
            ...DEFAULT_LANG_VOICES,
            ...(res.settings.language_voices || {}),
          },
          custom_greetings: {
            ...DEFAULT_CUSTOM_GREETINGS,
            ...(res.settings.custom_greetings || {}),
          },
        });
        setLanguages(res.languages);
        setVoices(res.voices);
      })
      .catch(() => {});
    fetchRetailers().then(setRetailers).catch(() => {});
  }, []);

  if (!settings) {
    return (
      <div className="vo-card p-6 text-center text-xs text-[#57534E]">
        Loading Language & Voice settings...
      </div>
    );
  }

  const enabledLangs = (settings.enabled_languages || ["te-IN", "hi-IN", "en-IN"]).filter(
    (c) => c === "te-IN" || c === "hi-IN" || c === "en-IN"
  );
  const activeSet = new Set(enabledLangs.length ? enabledLangs : ["te-IN", "hi-IN", "en-IN"]);
  const filteredLanguages = languages.filter(
    (l) => l.code === "auto" || activeSet.has(l.code) || l.code === settings.default_language
  );

  function toggleCheckboxLanguage(code: string) {
    if (!settings) return;
    const current = enabledLangs.length ? [...enabledLangs] : ["te-IN", "hi-IN", "en-IN"];
    const exists = current.includes(code);
    let next: string[];
    if (exists) {
      if (current.length <= 1) return;
      next = current.filter((c) => c !== code);
    } else {
      next = [...current, code];
    }
    const updatedDefault =
      settings.default_language !== "auto" && !next.includes(settings.default_language)
        ? "auto"
        : settings.default_language;

    setSettings({
      ...settings,
      enabled_languages: next,
      default_language: updatedDefault,
    });
  }

  function setVoiceForLang(langCode: string, speakerId: string) {
    if (!settings) return;
    const nextVoices = {
      ...DEFAULT_LANG_VOICES,
      ...(settings.language_voices || {}),
      [langCode]: speakerId,
    };
    setSettings({
      ...settings,
      language_voices: nextVoices,
      tts_speaker: langCode === "hi-IN" ? speakerId : settings.tts_speaker,
    });
  }

  function setGreetingForLang(langCode: string, val: string) {
    if (!settings) return;
    const nextGreetings = {
      ...DEFAULT_CUSTOM_GREETINGS,
      ...(settings.custom_greetings || {}),
      [langCode]: val,
    };
    setSettings({
      ...settings,
      custom_greetings: nextGreetings,
    });
  }

  async function handleSaveSettings() {
    if (!settings) return;
    setSaving(true);
    try {
      const res = await updateAgentSettings(settings);
      setSettings({
        ...res.settings,
        language_voices: {
          ...DEFAULT_LANG_VOICES,
          ...(res.settings.language_voices || {}),
        },
        custom_greetings: {
          ...DEFAULT_CUSTOM_GREETINGS,
          ...(res.settings.custom_greetings || {}),
        },
      });
      setSavedBanner(true);
      window.setTimeout(() => setSavedBanner(false), 2000);
    } finally {
      setSaving(false);
    }
  }

  async function handleRetailerLangChange(retailerId: number, lang: string) {
    const updated = await updateRetailerLanguage(retailerId, lang);
    setRetailers((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
    setSavedBanner(true);
    window.setTimeout(() => setSavedBanner(false), 1500);
  }

  async function handlePreview(langCode: string) {
    if (!settings || previewLangBusy) return;
    setPreviewLangBusy(langCode);
    try {
      const mappedVoices = settings.language_voices || DEFAULT_LANG_VOICES;
      const speaker = mappedVoices[langCode] || settings.tts_speaker || DEFAULT_LANG_VOICES[langCode];
      const customText = (settings.custom_greetings?.[langCode] || "").trim() || undefined;
      const res = await previewAgentVoice({
        language_code: langCode,
        tts_speaker: speaker,
        tts_pace: settings.tts_pace,
        text: customText,
      });
      if (res.audio_base64) {
        if (audioRef.current) audioRef.current.pause();
        const audio = new Audio(`data:audio/wav;base64,${res.audio_base64}`);
        audioRef.current = audio;
        await audio.play();
      } else if ("speechSynthesis" in window) {
        const utter = new SpeechSynthesisUtterance(res.text);
        utter.lang = langCode;
        window.speechSynthesis.speak(utter);
      }
    } finally {
      setPreviewLangBusy(null);
    }
  }

  return (
    <div className="space-y-5">
      <div className="vo-card p-5 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-[#FFF4EC] text-[#EA580C] ring-1 ring-[#FED7AA]">
              <Volume2 className="h-4 w-4" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-[#111111]">
                Language & Voice Center
              </h3>
              <p className="text-xs text-[#57534E]">
                Strictly locked to Telugu (తెలుగు), Hindi / Hinglish (हिन्दी), and English with dedicated bulbul:v4-flash voices per language.
              </p>
            </div>
          </div>

          {savedBanner && (
            <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-3 py-1 text-xs font-semibold text-emerald-700">
              <Check className="h-3.5 w-3.5" /> Settings Saved
            </span>
          )}
        </div>

        {/* Active 3 Languages + Behavior + Pace */}
        <div className="vo-subcard p-4 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs font-semibold text-[#111111]">
              Active Call & STT Languages
            </span>
            <span className="text-[11px] text-[#57534E]">
              At least one language stays enabled for automatic speech detection
            </span>
          </div>

          <div className="flex flex-wrap gap-2.5">
            {LOCKED_LANGS.map((lang) => {
              const checked = activeSet.has(lang.code);
              return (
                <label
                  key={lang.code}
                  className={`inline-flex cursor-pointer items-center gap-2 rounded-xl border px-3.5 py-2 text-xs font-semibold transition ${
                    checked
                      ? "border-[#FED7AA] bg-[#FFF4EC] text-[#C2410C]"
                      : "border-[#EAE5DD] bg-white text-[#57534E] hover:border-[#D6CFC4]"
                  }`}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => toggleCheckboxLanguage(lang.code)}
                    className="h-3.5 w-3.5 rounded accent-[#EA580C]"
                  />
                  <span>{lang.label}</span>
                </label>
              );
            })}
          </div>

          <div className="grid gap-3 md:grid-cols-3 pt-1">
            <div>
              <label className="block text-[11px] font-medium text-[#57534E]">
                Primary / Starting Language
              </label>
              <select
                value={settings.default_language}
                onChange={(e) => setSettings({ ...settings, default_language: e.target.value })}
                className="mt-1 w-full rounded-xl border border-[#EAE5DD] bg-white px-3 py-2 text-xs text-[#111111] focus:border-[#EA580C] focus:outline-none"
              >
                {filteredLanguages.map((l) => (
                  <option key={l.code} value={l.code}>
                    {l.label}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="block text-[11px] font-medium text-[#57534E]">
                Language Behavior
              </label>
              <select
                value={settings.language_mode}
                onChange={(e) =>
                  setSettings({
                    ...settings,
                    language_mode: e.target.value as "auto_mirror" | "fixed",
                  })
                }
                className="mt-1 w-full rounded-xl border border-[#EAE5DD] bg-white px-3 py-2 text-xs text-[#111111] focus:border-[#EA580C] focus:outline-none"
              >
                <option value="auto_mirror">Auto-Mirror Caller Language</option>
                <option value="fixed">Stick to Primary Language</option>
              </select>
            </div>

            <div>
              <label className="block text-[11px] font-medium text-[#57534E]">
                Speech Pace ({settings.tts_pace.toFixed(2)}x)
              </label>
              <input
                type="range"
                min="0.8"
                max="1.25"
                step="0.05"
                value={settings.tts_pace}
                onChange={(e) => setSettings({ ...settings, tts_pace: Number(e.target.value) })}
                className="mt-3 w-full accent-[#EA580C]"
              />
            </div>
          </div>
        </div>

        {/* Per-Language Voice Persona & Opening Greeting */}
        <div className="grid gap-3 md:grid-cols-3">
          {LOCKED_LANGS.map((lang) => {
            const langVoices = voices.filter((v) => v.lang === lang.code);
            const selectedVoice =
              settings.language_voices?.[lang.code] ||
              DEFAULT_LANG_VOICES[lang.code] ||
              langVoices[0]?.id ||
              "";
            const customGreeting = settings.custom_greetings?.[lang.code] || "";

            return (
              <div key={lang.code} className="vo-subcard p-4 space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-[#111111]">{lang.label}</span>
                  <button
                    type="button"
                    disabled={Boolean(previewLangBusy)}
                    onClick={() => handlePreview(lang.code)}
                    className="inline-flex items-center gap-1 rounded-lg border border-[#FED7AA] bg-[#FFF4EC] px-2.5 py-1 text-[11px] font-semibold text-[#C2410C] transition hover:bg-[#FFEDD5] disabled:opacity-50"
                  >
                    <Play className="h-3 w-3" />
                    {previewLangBusy === lang.code ? "Playing..." : "Preview Voice"}
                  </button>
                </div>

                <div>
                  <label className="block text-[11px] font-medium text-[#57534E]">
                    Voice Persona (bulbul:v4-flash)
                  </label>
                  <select
                    value={selectedVoice}
                    onChange={(e) => setVoiceForLang(lang.code, e.target.value)}
                    className="mt-1 w-full rounded-xl border border-[#EAE5DD] bg-white px-2.5 py-1.5 text-xs text-[#111111] focus:border-[#EA580C] focus:outline-none"
                  >
                    {langVoices.map((v) => (
                      <option key={`${lang.code}-${v.id}`} value={v.id}>
                        {v.label}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label className="block text-[11px] font-medium text-[#57534E]">
                    Custom Opening Greeting (Optional)
                  </label>
                  <textarea
                    rows={2}
                    value={customGreeting}
                    onChange={(e) => setGreetingForLang(lang.code, e.target.value)}
                    placeholder={`Blank uses natural default for ${lang.code}`}
                    className="mt-1 w-full rounded-xl border border-[#EAE5DD] bg-white px-2.5 py-1.5 text-xs text-[#111111] placeholder:text-stone-400 focus:border-[#EA580C] focus:outline-none"
                  />
                </div>
              </div>
            );
          })}
        </div>

        {/* Agent Voice Notes */}
        <div>
          <label className="block text-[11px] font-medium text-[#57534E]">
            Agent Voice Notes & Desk Instructions (Applied across all calls)
          </label>
          <textarea
            rows={2}
            value={settings.voice_notes}
            onChange={(e) => setSettings({ ...settings, voice_notes: e.target.value })}
            placeholder="e.g., Speak warmly like a local mandi desk. Mention same-day afternoon dispatch for orders before 2 PM."
            className="mt-1 w-full rounded-xl border border-[#EAE5DD] bg-white px-3 py-2 text-xs text-[#111111] placeholder:text-stone-400 focus:border-[#EA580C] focus:outline-none"
          />
        </div>

        {/* Retailer Default Languages */}
        {retailers.length > 0 && (
          <div className="vo-subcard p-4 space-y-2.5">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-[#111111]">
              <Store className="h-3.5 w-3.5 text-[#EA580C]" />
              Retailer Default Languages (Saved Immediately)
            </div>
            <div className="grid gap-2.5 md:grid-cols-3">
              {retailers.map((r) => (
                <div
                  key={r.id}
                  className="flex items-center justify-between gap-2 rounded-xl border border-[#EAE5DD] bg-white px-3 py-2 text-xs"
                >
                  <div className="min-w-0">
                    <div className="truncate font-semibold text-[#111111]">{r.shop_name}</div>
                    <div className="text-[11px] text-[#57534E]">{r.phone}</div>
                  </div>
                  <select
                    value={
                      r.preferred_lang === "te-IN" || r.preferred_lang === "en-IN"
                        ? r.preferred_lang
                        : "hi-IN"
                    }
                    onChange={(e) => handleRetailerLangChange(r.id, e.target.value)}
                    className="rounded-lg border border-[#EAE5DD] bg-[#FAF8F5] px-2 py-1 text-[11px] font-medium text-[#111111] focus:border-[#EA580C] focus:outline-none"
                  >
                    <option value="te-IN">Telugu (te-IN)</option>
                    <option value="hi-IN">Hindi (hi-IN)</option>
                    <option value="en-IN">English (en-IN)</option>
                  </select>
                </div>
              ))}
            </div>
          </div>
        )}

        <div className="flex justify-end">
          <button
            type="button"
            disabled={saving}
            onClick={handleSaveSettings}
            className="inline-flex items-center gap-2 rounded-xl bg-[#EA580C] px-4 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-[#C2410C] disabled:opacity-50"
          >
            <Save className="h-3.5 w-3.5" />
            {saving ? "Saving Settings..." : "Save Settings"}
          </button>
        </div>
      </div>
    </div>
  );
}

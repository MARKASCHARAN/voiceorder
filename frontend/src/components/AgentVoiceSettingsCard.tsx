import { useEffect, useRef, useState } from "react";
import { Check, Play, RefreshCw, Save, Store, Volume2 } from "lucide-react";
import {
  fetchAgentSettings,
  fetchRetailers,
  previewAgentVoice,
  syncCartesiaVoices,
  updateAgentSettings,
  updateRetailerLanguage,
} from "../api/client";
import type {
  AgentSettings,
  CartesiaCatalog,
  LanguageOption,
  Retailer,
  TtsProviderMode,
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

const DEFAULT_CARTESIA_VOICES: Record<string, string> = {
  "te-IN": "",
  "hi-IN": "",
  "en-IN": "",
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
  const [cartesiaCatalog, setCartesiaCatalog] = useState<CartesiaCatalog | null>(null);
  const [retailers, setRetailers] = useState<Retailer[]>([]);
  const [saving, setSaving] = useState(false);
  const [syncingCartesia, setSyncingCartesia] = useState(false);
  const [savedBanner, setSavedBanner] = useState(false);
  const [previewLangBusy, setPreviewLangBusy] = useState<string | null>(null);
  const [previewStatus, setPreviewStatus] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  useEffect(() => {
    fetchAgentSettings()
      .then((res) => {
        setSettings({
          ...res.settings,
          tts_provider: res.settings.tts_provider || "auto",
          language_voices: {
            ...DEFAULT_LANG_VOICES,
            ...(res.settings.language_voices || {}),
          },
          cartesia_voices: {
            ...DEFAULT_CARTESIA_VOICES,
            ...(res.settings.cartesia_voices || {}),
          },
          custom_greetings: {
            ...DEFAULT_CUSTOM_GREETINGS,
            ...(res.settings.custom_greetings || {}),
          },
        });
        setLanguages(res.languages);
        setVoices(res.voices);
        setCartesiaCatalog(res.cartesia || null);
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

  function setCartesiaVoiceForLang(langCode: string, voiceId: string) {
    if (!settings) return;
    setSettings({
      ...settings,
      cartesia_voices: {
        ...DEFAULT_CARTESIA_VOICES,
        ...(settings.cartesia_voices || {}),
        [langCode]: voiceId,
      },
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

  async function handleSyncCartesia() {
    setSyncingCartesia(true);
    try {
      const cat = await syncCartesiaVoices(true);
      setCartesiaCatalog(cat);
    } finally {
      setSyncingCartesia(false);
    }
  }

  async function handleSaveSettings() {
    if (!settings) return;
    setSaving(true);
    try {
      const res = await updateAgentSettings(settings);
      setSettings({
        ...res.settings,
        tts_provider: res.settings.tts_provider || "auto",
        language_voices: {
          ...DEFAULT_LANG_VOICES,
          ...(res.settings.language_voices || {}),
        },
        cartesia_voices: {
          ...DEFAULT_CARTESIA_VOICES,
          ...(res.settings.cartesia_voices || {}),
        },
        custom_greetings: {
          ...DEFAULT_CUSTOM_GREETINGS,
          ...(res.settings.custom_greetings || {}),
        },
      });
      if (res.cartesia) setCartesiaCatalog(res.cartesia);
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
    setPreviewStatus(null);
    try {
      const mappedVoices = settings.language_voices || DEFAULT_LANG_VOICES;
      const speaker = mappedVoices[langCode] || settings.tts_speaker || DEFAULT_LANG_VOICES[langCode];
      const cartesiaId =
        (settings.cartesia_voices?.[langCode] || "").trim() ||
        cartesiaCatalog?.recommended_defaults?.[langCode] ||
        undefined;
      const customText = (settings.custom_greetings?.[langCode] || "").trim() || undefined;
      const res = await previewAgentVoice({
        language_code: langCode,
        tts_speaker: speaker,
        tts_pace: settings.tts_pace,
        tts_provider: settings.tts_provider || "auto",
        cartesia_voice_id: cartesiaId,
        text: customText,
      });
      setPreviewStatus(
        `${langCode}: ${res.tts_provider || "browser"}${res.error ? ` (${res.error})` : ""}`
      );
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
                Locked to Telugu (తెలుగు), Hindi / Hinglish (हिन्दी), and English with Cartesia Sonic 3.6 + automatic Sarvam bulbul:v4-flash fallback.
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {previewStatus && (
              <span className="rounded-full border border-[#EAE5DD] bg-[#FAF8F5] px-2.5 py-1 text-[11px] font-medium text-[#57534E]">
                {previewStatus}
              </span>
            )}
            {savedBanner && (
              <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-3 py-1 text-xs font-semibold text-emerald-700">
                <Check className="h-3.5 w-3.5" /> Settings Saved
              </span>
            )}
          </div>
        </div>

        {/* TTS Engine + Cartesia Voice Library Sync */}
        <div className="vo-subcard p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-xs font-semibold text-[#111111]">
                Voice Synthesis Engine (Cartesia Sonic 3.6 &amp; Sarvam Fallback)
              </div>
              <div className="text-[11px] text-[#57534E]">
                {cartesiaCatalog?.configured
                  ? `Cartesia connected · ${cartesiaCatalog.voices.length} Telugu/Hindi/English voices indexed`
                  : "Set CARTESIA_API_KEY in .env to enable Cartesia Sonic 3.6 (Sarvam fallback active cleanly)"}
              </div>
              {cartesiaCatalog?.error && (
                <div className="mt-0.5 text-[11px] text-amber-700">
                  Cartesia API note: {cartesiaCatalog.error}
                </div>
              )}
            </div>

            <div className="flex items-center gap-2">
              <span
                className={`inline-flex items-center rounded-full border px-2.5 py-1 text-[11px] font-semibold ${
                  cartesiaCatalog?.configured
                    ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                    : "border-amber-200 bg-amber-50 text-amber-700"
                }`}
              >
                {cartesiaCatalog?.configured ? "Cartesia Live" : "Key Missing · Sarvam Active"}
              </span>
              <button
                type="button"
                disabled={syncingCartesia}
                onClick={handleSyncCartesia}
                className="inline-flex items-center gap-1.5 rounded-xl border border-[#EAE5DD] bg-white px-3 py-1.5 text-[11px] font-semibold text-[#111111] transition hover:border-[#EA580C] disabled:opacity-50"
              >
                <RefreshCw className={`h-3 w-3 ${syncingCartesia ? "animate-spin" : ""}`} />
                {syncingCartesia ? "Syncing..." : "Sync Voice Library"}
              </button>
            </div>
          </div>

          <div className="grid gap-3 md:grid-cols-3">
            <div className="md:col-span-2">
              <label className="block text-[11px] font-medium text-[#57534E]">
                Active TTS Routing Mode
              </label>
              <select
                value={settings.tts_provider || "auto"}
                onChange={(e) =>
                  setSettings({
                    ...settings,
                    tts_provider: e.target.value as TtsProviderMode,
                  })
                }
                className="mt-1 w-full rounded-xl border border-[#EAE5DD] bg-white px-3 py-2 text-xs text-[#111111] focus:border-[#EA580C] focus:outline-none"
              >
                <option value="auto">Auto (Cartesia Sonic 3.6 → Sarvam Fallback)</option>
                <option value="cartesia">Cartesia Sonic 3.6 Primary (Sarvam Failover)</option>
                <option value="sarvam">Sarvam bulbul:v4-flash Only</option>
              </select>
            </div>
            <div className="rounded-xl border border-[#EAE5DD] bg-white px-3 py-2 text-[11px] text-[#57534E]">
              <div className="font-semibold text-[#111111]">STT Unchanged</div>
              <div>Sarvam saaras:v4 codemix handles Telugu/Hindi/English speech input.</div>
            </div>
          </div>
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
            const cartesiaOptions =
              cartesiaCatalog?.voices_by_lang?.[lang.code] ||
              cartesiaCatalog?.voices ||
              [];
            const selectedCartesiaId = settings.cartesia_voices?.[lang.code] || "";
            const recommendedCartesiaId = cartesiaCatalog?.recommended_defaults?.[lang.code] || "";
            const recommendedVoiceObj = cartesiaOptions.find((v) => v.id === recommendedCartesiaId);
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
                    Cartesia Voice Library (sonic-3.6)
                  </label>
                  <select
                    value={
                      cartesiaOptions.some((v) => v.id === selectedCartesiaId)
                        ? selectedCartesiaId
                        : ""
                    }
                    onChange={(e) => setCartesiaVoiceForLang(lang.code, e.target.value)}
                    disabled={!cartesiaOptions.length}
                    className="mt-1 w-full rounded-xl border border-[#EAE5DD] bg-white px-2.5 py-1.5 text-xs text-[#111111] focus:border-[#EA580C] focus:outline-none disabled:bg-stone-50 disabled:text-stone-400"
                  >
                    <option value="">
                      {recommendedVoiceObj
                        ? `Auto Recommended: ${recommendedVoiceObj.name}`
                        : cartesiaOptions.length
                          ? "Auto Recommended Voice"
                          : "Sync with CARTESIA_API_KEY or paste UUID below"}
                    </option>
                    {cartesiaOptions.map((cv) => (
                      <option key={`${lang.code}-${cv.id}`} value={cv.id}>
                        {cv.name}
                        {cv.gender ? ` · ${cv.gender}` : ""}
                        {cv.is_featured ? " ★" : ""}
                      </option>
                    ))}
                  </select>
                  <input
                    type="text"
                    value={selectedCartesiaId}
                    onChange={(e) => setCartesiaVoiceForLang(lang.code, e.target.value)}
                    placeholder="Or paste Cartesia voice UUID..."
                    className="mt-1.5 w-full rounded-xl border border-[#EAE5DD] bg-white px-2.5 py-1.5 font-mono text-[11px] text-[#111111] placeholder:font-sans placeholder:text-stone-400 focus:border-[#EA580C] focus:outline-none"
                  />
                </div>

                <div>
                  <label className="block text-[11px] font-medium text-[#57534E]">
                    Sarvam Fallback Voice (bulbul:v4-flash)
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

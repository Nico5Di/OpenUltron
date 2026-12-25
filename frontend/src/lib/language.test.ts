import { describe, expect, it } from 'vitest';
import { baseLang, isEnglish, isHindi, pickVoiceFor, replyIn } from './language';

describe('isHindi (which voice reads it)', () => {
  it.each(['आज मौसम अच्छा है', 'YouTube Music खोल दिया, sir', 'नमस्ते'])('Hindi: %s', (t) => expect(isHindi(t)).toBe(true));
  it.each(['The word is नमस्ते, it means hello to you', 'Good morning, sir', '12:30', ''])('not Hindi: %s', (t) => expect(isHindi(t)).toBe(false));
});

describe('replyIn', () => {
  it.each(['What is the weather today?', 'Call me tomorrow', 'Switch to humanoid', 'Play Tum Hi Ho by Arijit Singh on the speaker'])('English: %s', (t) =>
    expect(replyIn(t, 'en-IN')).toMatch(/in English only/),
  );
  it.each(['आज मौसम कैसा है', 'aaj mausam kaisa hai', 'mujhe batao kya time hua', 'kya hai'])('Hindi: %s', (t) =>
    expect(replyIn(t, 'en-IN')).toMatch(/in simple Hindi/),
  );
  it('leaves a language chosen in Settings alone', () => {
    expect(replyIn('What is the weather?', 'hi-IN')).toBe('');
    expect(replyIn('What is the weather?', 'pt-BR')).toBe('');
  });
  it('says nothing about numbers alone', () => expect(replyIn('12', 'en-IN')).toBe(''));
});

describe('Spanish in a setting', () => {
  it('reads the language off a region', () => {
    expect(baseLang('es-ES')).toBe('es');
    expect(baseLang('ES-es')).toBe('es'); // the browser reports it in either case
    expect(baseLang('en')).toBe('en');
  });

  it.each(['en-IN', 'en-US', 'en-GB'])('English needs no special voice: %s', (l) => expect(isEnglish(l)).toBe(true));
  it.each(['es-ES', 'hi-IN', 'pt-BR', 'es-419'])('not English: %s', (l) => expect(isEnglish(l)).toBe(false));

  // The defect: pickBrowserVoice fell back through en-GB and then any /^en/ voice, so
  // a Spanish reply was read by an English voice, and Spanish was never spoken at all.
  it('picks a voice of the chosen language, not an English fallback', () => {
    const voices = [
      { name: 'Microsoft Ryan Online (Natural)', lang: 'en-GB' },
      { name: 'Microsoft Elena Online (Natural)', lang: 'es-ES' },
    ];
    expect(pickVoiceFor(voices, 'es-ES')?.name).toBe('Microsoft Elena Online (Natural)');
    expect(pickVoiceFor(voices, 'es-419')?.name).toBe('Microsoft Elena Online (Natural)');
  });

  it('honours a voice chosen by name, even one of another language', () => {
    const voices = [
      { name: 'A', lang: 'en-GB' },
      { name: 'B', lang: 'es-ES' },
    ];
    expect(pickVoiceFor(voices, 'es-ES', 'A')?.name).toBe('A');
  });

  // With no Spanish voice installed the caller must set utterance.lang instead of
  // forcing an English voice on Spanish words (which is what it did before).
  it('returns nothing rather than an English voice when the language is missing', () => {
    expect(pickVoiceFor([{ name: 'Ryan', lang: 'en-GB' }], 'es-ES')).toBeUndefined();
  });
});

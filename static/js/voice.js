/**
 * Browser Web Speech API (Recognition + SpeechSynthesis) wrapper with
 * microphone permission handling, language fallback, and TTS feedback.
 */
window.SiteVoiceSpeech = (() => {
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition || null;
  const hasSynthesis = "speechSynthesis" in window;

  let activeRecognition = null;
  let isListening = false;

  function getCapabilities() {
    const secureOrigin =
      window.isSecureContext ||
      window.location.hostname === "localhost" ||
      window.location.hostname === "127.0.0.1";
    return {
      recognitionSupported: Boolean(SpeechRecognition),
      synthesisSupported: hasSynthesis,
      secureOrigin,
      hasMediaDevices: Boolean(navigator.mediaDevices && navigator.mediaDevices.getUserMedia),
    };
  }

  function speak(text, lang = "en-IN", enabled = true) {
    if (!enabled || !hasSynthesis || !text) return;
    try {
      window.speechSynthesis.cancel();
      const utterance = new SpeechSynthesisUtterance(text);
      const voices = window.speechSynthesis.getVoices();
      const langBase = lang.split("-")[0];
      const regionalVoice =
        voices.find((v) => v.lang === lang) ||
        voices.find((v) => v.lang.startsWith(langBase));
      const preferred =
        regionalVoice ||
        voices.find((v) => v.lang === "en-IN") ||
        voices.find((v) => v.lang.startsWith("en"));
      utterance.lang = regionalVoice ? lang : "en-IN";
      if (preferred) {
        utterance.voice = preferred;
      }
      utterance.rate = 1.02;
      utterance.pitch = 1.0;
      window.speechSynthesis.speak(utterance);
    } catch (_err) {
      // Never crash if browser speech synthesis throws
    }
  }

  function stopListening() {
    const rec = activeRecognition;
    activeRecognition = null;
    isListening = false;
    if (rec) {
      try {
        rec.stop();
      } catch (_e) {
        // Ignore stop error
      }
    }
  }

  async function requestMicPermissionIfNeeded() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      return { ok: true };
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      stream.getTracks().forEach((t) => t.stop());
      return { ok: true };
    } catch (err) {
      const name = err && err.name ? err.name : "PermissionError";
      if (name === "NotAllowedError" || name === "PermissionDeniedError") {
        return {
          ok: false,
          code: "mic-denied",
          message: "Microphone permission denied. Please allow mic access or use the text command bar below.",
        };
      }
      if (name === "NotFoundError" || name === "DevicesNotFoundError") {
        return {
          ok: false,
          code: "no-mic",
          message: "No microphone detected on this device. Use the text command fallback below.",
        };
      }
      return {
        ok: false,
        code: "mic-error",
        message: "Microphone unavailable. Use the text command fallback below.",
      };
    }
  }

  async function startListening({ lang = "en-IN", onInterim, onResult, onState, onError }) {
    const caps = getCapabilities();
    if (!caps.recognitionSupported) {
      onError?.({
        code: "unsupported",
        message: "Browser speech recognition is unavailable here (best in Chrome/Edge). Use the text command bar below.",
      });
      return;
    }

    if (isListening) {
      stopListening();
      return;
    }

    onState?.("requesting", "Requesting microphone access...");
    const micCheck = await requestMicPermissionIfNeeded();
    if (!micCheck.ok) {
      onState?.("error", micCheck.message);
      onError?.(micCheck);
      return;
    }

    const recognition = new SpeechRecognition();
    activeRecognition = recognition;
    recognition.lang = lang;
    recognition.interimResults = true;
    recognition.continuous = false;
    recognition.maxAlternatives = 1;

    let finalTranscript = "";
    const confidenceScores = [];

    recognition.onstart = () => {
      if (activeRecognition !== recognition) return;
      isListening = true;
      onState?.("listening", `Listening (${lang})... Speak clearly`);
    };

    recognition.onresult = (event) => {
      if (activeRecognition !== recognition) return;
      let interim = "";
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const alt = event.results[i][0];
        const piece = alt.transcript;
        if (event.results[i].isFinal) {
          finalTranscript += `${piece} `;
          if (typeof alt.confidence === "number" && alt.confidence > 0) {
            confidenceScores.push(alt.confidence);
          }
        } else {
          interim += piece;
        }
      }
      const display = (finalTranscript + interim).trim();
      if (display) {
        onInterim?.(display);
      }
    };

    recognition.onerror = (event) => {
      if (activeRecognition !== recognition) return;
      isListening = false;
      activeRecognition = null;
      const errCode = event.error || "unknown";
      let msg = "Command not recognized. Please try again or type your command.";
      if (errCode === "not-allowed" || errCode === "service-not-allowed") {
        msg = "Microphone permission blocked. Allow mic access in browser settings or use text fallback.";
      } else if (errCode === "audio-capture") {
        msg = "Microphone not found or busy. Use text fallback below.";
      } else if (errCode === "language-not-supported") {
        msg = `Browser speech service rejected language ${lang}. Check browser/OS speech support or use the text command bar below.`;
      } else if (errCode === "no-speech") {
        msg = "No speech detected. Tap START SITE LOG and speak near the mic.";
      } else if (errCode === "network") {
        msg = "Browser speech service needs internet connectivity. Use the offline text command bar below.";
      }
      onState?.("error", msg);
      onError?.({ code: errCode, message: msg });
    };

    recognition.onend = () => {
      if (activeRecognition !== recognition) return;
      const wasListening = isListening;
      isListening = false;
      activeRecognition = null;
      const cleaned = finalTranscript.trim();
      if (cleaned) {
        const avgConfidence =
          confidenceScores.length > 0
            ? confidenceScores.reduce((sum, val) => sum + val, 0) / confidenceScores.length
            : null;
        onResult?.({ transcript: cleaned, confidence: avgConfidence });
      } else if (wasListening) {
        onState?.("idle", "No speech recognized. Try again or use text fallback.");
      }
    };

    try {
      recognition.start();
    } catch (err) {
      isListening = false;
      onState?.("idle", "Unable to start speech recognition.");
      onError?.({ code: "start-failed", message: err.message || "Speech recognition failed to start." });
    }
  }

  return {
    getCapabilities,
    startListening,
    stopListening,
    speak,
    isListening: () => isListening,
  };
})();

// explica-voz: the voice of Explica Áudio, as one self-contained program.
//
// It reads one JSON request on stdin and writes one .wav and one .mp3 with everything in it, spoken by ZONOS3-Mini
// (Zyphra) on the CPU. The answer is one JSON object on stdout; the engine's own messages go to stderr.
//
//   {"modelo": "modelos/zonos3", "saida": "audios/exemplo", "velocidade": 1.0, "silencio": 0.5, "falas": [{
//      "texto": "...", "idioma": "pt", "voz": "<192 float32, base64>", "tom": 110, "controles": {"mood.valence": 1},
//      "semente": 1}]}
//
//   {"ok": true, "duracao_s": 38.2, "tentativas": 1, "completa": true, "mp3": true, "carregar_s": 1.2, "total_s": 9.1}
//
// Paths are relative to the current folder and plain ASCII, so an accent in the user's name is never a problem.
//
// Each text is spoken in one go, which lets the intonation run across paragraphs. The sound is put together while the
// voice is still speaking. Two things can go wrong, and both make it start again from another seed: skipping a stretch
// or getting stuck (the model's own attention says which word it is reading), and turning into someone else's voice
// halfway through, which the model does now and then ("tom" is the usual pitch of the voice, in Hz).
#include "compat.h"

#include "ggml-cpu.h"
#include "json.hpp"
#include "lame.h"
#include "wav.h"
#include "zac.h"
#include "zonos3-generation.h"
#include "zonos3-laci.h"
#include "zonos3-steer.h"
#include "zonos3-text.h"
#include "zonos3.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstdio>
#include <iostream>
#include <iterator>
#include <limits>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#else
#include <unistd.h>
#endif

using json = nlohmann::json;
using samples = std::vector<float>;

static const char * const VERSION = "1.1.0";
static const int ATTEMPTS = 4;                     // takes of one text before settling for the best one
static const double SAME_VOICE = 1.4;              // a few seconds this many times above or below the usual pitch: another voice
static const double FRAMES_PER_TOKEN_MAX = 9.0;    // about three times the usual pace: past this, something is wrong
static const double LEAD_IN_S = 0.15, TAIL_S = 0.35;
static const double KEEP_BEFORE_S = 0.03, KEEP_AFTER_S = 0.10;
static const double LONGEST_PAUSE_S = 0.65;
static const double QUIET_DB = -32.0;              // this far below the usual loudness counts as a pause
static const double SPEECH_DB = -15.0;             // every voice is brought to this average loudness, about a podcast's
static const double PEAK = 0.89;                   // and no sample goes past this (-1 dB)
static const int MP3_KBPS = 64;                    // the player in the chat gets the .mp3 in one message

struct request_error : std::runtime_error { using std::runtime_error::runtime_error; };

static double seconds_since(std::chrono::steady_clock::time_point start) {
    return std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
}

static double rounded(double value, int places) {
    const double scale = std::pow(10.0, places);
    return std::round(value * scale) / scale;
}

// Speaking and putting the sound together happen at the same time, with half of the cores each. Hyper-threads
// slow this kind of work down, and more than 4 threads each hardly help.
static int threads_for_each() {
    const int logical = std::max(1, (int) std::thread::hardware_concurrency());
    const int cores = logical <= 4 ? logical : std::max(4, logical / 2);
    return std::max(1, std::min(4, cores / 2));
}

static std::vector<float> floats_from_base64(const std::string & text) {
    static const std::string digits = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::vector<unsigned char> bytes;
    unsigned int buffer = 0;
    int bits = 0;
    for (char c : text) {
        const size_t value = digits.find(c);
        if (value == std::string::npos) continue;
        buffer = (buffer << 6) | (unsigned int) value;
        if ((bits += 6) >= 8) bytes.push_back((unsigned char) ((buffer >> (bits -= 8)) & 0xff));
    }
    std::vector<float> values(bytes.size() / 4);
    memcpy(values.data(), bytes.data(), values.size() * 4);
    return values;
}

// ---- the sound after the model: trim, long pauses, speed, loudness ------------------------------

struct quiet_frames {
    std::vector<char> quiet;   // one per 10 ms
    size_t frame = 1;
};

static quiet_frames find_quiet(const samples & x, int rate) {
    quiet_frames q;
    q.frame = std::max<size_t>(1, rate / 100);
    const size_t n = x.size() / q.frame;
    std::vector<double> loud(n);
    for (size_t i = 0; i < n; ++i) {
        double sum = 0;
        for (size_t j = 0; j < q.frame; ++j) sum += (double) x[i * q.frame + j] * x[i * q.frame + j];
        loud[i] = std::sqrt(sum / q.frame);
    }
    if (!n) return q;
    std::vector<double> smooth(n), sorted;
    for (size_t i = 0; i < n; ++i)
        smooth[i] = ((i ? loud[i - 1] : 0) + loud[i] + (i + 1 < n ? loud[i + 1] : 0)) / 3;
    sorted = smooth;
    std::sort(sorted.begin(), sorted.end());
    const double limit = sorted[(size_t) (0.95 * (n - 1))] * std::pow(10.0, QUIET_DB / 20);
    q.quiet.resize(n);
    for (size_t i = 0; i < n; ++i) q.quiet[i] = smooth[i] < limit;
    return q;
}

static void fade(samples & x, size_t from, size_t count, bool in) {
    for (size_t i = 0; i < count && from + i < x.size(); ++i)
        x[from + i] *= (float) (in ? i : count - i) / (float) count;
}

static samples trim(const samples & x, int rate) {
    const quiet_frames q = find_quiet(x, rate);
    size_t first = 0, last = q.quiet.size();
    while (first < last && q.quiet[first]) ++first;
    while (last > first && q.quiet[last - 1]) --last;
    if (first == last) return {};
    const size_t before = (size_t) (KEEP_BEFORE_S * rate), after = (size_t) (KEEP_AFTER_S * rate);
    const size_t start = first * q.frame > before ? first * q.frame - before : 0;
    samples y(x.begin() + start, x.begin() + std::min(x.size(), last * q.frame + after));
    fade(y, 0, std::min(y.size(), (size_t) rate / 100), true);
    const size_t out = std::min(y.size(), (size_t) (0.03 * rate));
    fade(y, y.size() - out, out, false);
    return y;
}

// Take the middle out of the pauses that last longer than `longest`. The edges stay, so no word is touched.
static samples shorten_pauses(const samples & x, int rate, double longest) {
    const quiet_frames q = find_quiet(x, rate);
    const size_t keep = (size_t) (longest * rate), blend = (size_t) (0.006 * rate);
    samples y;
    size_t copied = 0;
    for (size_t i = 0; i < q.quiet.size();) {
        if (!q.quiet[i]) { ++i; continue; }
        size_t end = i;
        while (end < q.quiet.size() && q.quiet[end]) ++end;
        const size_t a = i * q.frame, b = end * q.frame;
        if (i > 0 && end < q.quiet.size() && b - a > keep + 2 * blend) {
            const size_t cut = a + keep / 2, resume = b - keep / 2;
            y.insert(y.end(), x.begin() + copied, x.begin() + cut);
            for (size_t j = 0; j < blend; ++j) {
                const float w = (float) j / (float) blend;
                y.push_back(x[cut + j] * (1 - w) + x[resume + j] * w);
            }
            copied = resume + blend;
        }
        i = end;
    }
    y.insert(y.end(), x.begin() + copied, x.end());
    return y;
}

// Faster or slower at the same pitch (WSOLA, as podcast players do): overlap 40 ms windows, each taken where the
// sound lines up best with what is already there.
static samples change_speed(const samples & x, int rate, double speed) {
    if (std::fabs(speed - 1.0) < 0.005 || x.size() < (size_t) rate / 5) return x;
    const long half = rate / 50, window = 2 * half, reach = rate / 100, size = (long) x.size();
    std::vector<float> hann(window);
    for (long i = 0; i < window; ++i) hann[i] = (float) (0.5 - 0.5 * std::cos(2 * 3.14159265358979 * i / window));
    samples y((size_t) (size / speed) + window, 0.0f);
    long previous = 0;                              // where the last window was taken from
    for (long k = 0;; ++k) {
        const long out = k * half, ideal = (long) (out * speed);
        if (ideal + window + reach >= size || out + window >= (long) y.size()) { y.resize(std::max(0L, out + half)); break; }
        long best = ideal;
        if (k) {
            const long follow = previous + half;    // what would come next if nothing changed
            double best_score = -1e30;
            auto score = [&](long at) {
                double dot = 0, energy = 1e-9;
                for (long i = 0; i < half; i += 4) {
                    dot += (double) x[at + i] * x[follow + i];
                    energy += (double) x[at + i] * x[at + i];
                }
                return dot / std::sqrt(energy);
            };
            auto look = [&](long from, long to, long step) {
                for (long at = std::max(0L, from); at <= to; at += step) {
                    const double s = score(at);
                    if (s > best_score) { best_score = s; best = at; }
                }
            };
            look(ideal - reach, ideal + reach, 8);
            look(best - 7, best + 7, 1);
        }
        for (long i = 0; i < window; ++i) y[out + i] += x[best + i] * (k == 0 && i < half ? 1.0f : hann[i]);
        previous = best;
    }
    return y;
}

// Holds back the few peaks that would go past PEAK: the volume starts to give way 5 ms before each one and comes back
// in about 50 ms, so it is not heard.
static void hold_peaks(samples & x, int rate) {
    const size_t ahead = std::max<size_t>(1, rate / 200);
    std::vector<float> room(x.size(), 1.0f);
    for (size_t i = 0; i < x.size(); ++i) {
        const float limit = (float) PEAK / std::max((float) PEAK, std::fabs(x[i]));
        if (limit < 1)
            for (size_t j = i > ahead ? i - ahead : 0; j <= i; ++j) room[j] = std::min(room[j], limit);
    }
    const float back = 1.0f - (float) std::exp(-1.0 / (0.05 * rate));
    float now = 1.0f;
    double sum = (double) ahead;
    std::vector<float> last(ahead, 1.0f);
    for (size_t i = 0; i < x.size(); ++i) {
        now = std::min(room[i], now + (1.0f - now) * back);
        sum += now - last[i % ahead];
        last[i % ahead] = now;
        x[i] *= (float) (sum / ahead);
    }
}

static void level(samples & x, int rate) {
    float peak = 0;
    for (float v : x) peak = std::max(peak, std::fabs(v));
    if (peak <= 0) return;
    double sum = 0;
    size_t count = 0;
    for (float v : x)
        if (std::fabs(v) > peak * 0.03f) { sum += (double) v * v; ++count; }
    const double gain = std::pow(10.0, SPEECH_DB / 20) / std::sqrt(sum / count);
    for (float & v : x) v = (float) (v * gain);
    hold_peaks(x, rate);
}

static samples finish(const samples & spoken, int rate, double speed) {
    // Slower speech stretches the pauses too, so they are cut a bit shorter before that.
    samples x = change_speed(shorten_pauses(trim(spoken, rate), rate, LONGEST_PAUSE_S * std::min(1.0, speed)), rate, speed);
    level(x, rate);
    return x;
}

static bool write_mp3(const std::string & path, const samples & x, int rate) {
    lame_t lame = lame_init();
    if (!lame) return false;
    lame_set_num_channels(lame, 1);
    lame_set_mode(lame, MONO);
    lame_set_in_samplerate(lame, rate);
    lame_set_brate(lame, MP3_KBPS);
    lame_set_quality(lame, 2);
    lame_set_bWriteVbrTag(lame, 0);     // it would reserve a first frame that nobody fills in
    std::vector<unsigned char> bytes((size_t) (1.25 * x.size()) + 16384);
    int size = -1;
    if (lame_init_params(lame) >= 0) {
        std::vector<short> pcm(x.size());
        for (size_t i = 0; i < x.size(); ++i) pcm[i] = (short) std::lround(std::max(-1.0f, std::min(1.0f, x[i])) * 32767);
        size = lame_encode_buffer(lame, pcm.data(), pcm.data(), (int) pcm.size(), bytes.data(), (int) bytes.size());
        if (size >= 0) {
            const int rest = lame_encode_flush(lame, bytes.data() + size, (int) bytes.size() - size);
            size = rest < 0 ? -1 : size + rest;
        }
    }
    lame_close(lame);
    if (size <= 0) return false;
    FILE * file = fopen(path.c_str(), "wb");
    if (!file) return false;
    const bool written = fwrite(bytes.data(), 1, (size_t) size, file) == (size_t) size;
    return fclose(file) == 0 && written;
}

// The pitch of a stretch of speech, in Hz: how fast it repeats itself (autocorrelation), 50 times per second, and the
// median of that. 0 when there is too little voice in it to tell.
static double usual_pitch(const float * x, size_t n, int rate) {
    const int step = std::max(1, rate / 5500);              // enough for the pitch of any voice
    const double slow = (double) rate / step;
    const int window = (int) (0.04 * slow), hop = (int) (0.02 * slow), first = (int) (slow / 400), last = (int) (slow / 60);
    samples y(n / step);
    for (size_t i = 0; i < y.size(); ++i) {
        for (int j = 0; j < step; ++j) y[i] += x[i * step + j];
        y[i] /= (float) step;
    }
    auto energy = [&](size_t at) {
        double sum = 1e-9;
        for (int i = 0; i < window; ++i) sum += (double) y[at + i] * y[at + i];
        return sum;
    };
    double loudest = 0;
    for (size_t at = 0; at + window + last < y.size(); at += hop) loudest = std::max(loudest, energy(at));
    std::vector<double> pitches, alike(last + 1);
    for (size_t at = 0; at + window + last < y.size(); at += hop) {
        const double here = energy(at);
        if (here < loudest * 0.02) continue;
        double best = 0;
        for (int lag = first; lag <= last; ++lag) {
            double sum = 0;
            for (int i = 0; i < window; ++i) sum += (double) y[at + i] * y[at + i + lag];
            alike[lag] = sum / std::sqrt(here * energy(at + lag));
            best = std::max(best, alike[lag]);
        }
        if (best < 0.7) continue;                           // a consonant, or noise
        for (int lag = first + 1; lag < last; ++lag)        // the shortest repetition that is about as good as the best
            if (alike[lag] > 0.88 * best && alike[lag] >= alike[lag - 1] && alike[lag] >= alike[lag + 1]) {
                pitches.push_back(slow / lag);
                break;
            }
    }
    if (pitches.size() < 40) return 0;
    std::nth_element(pitches.begin(), pitches.begin() + pitches.size() / 2, pitches.end());
    return pitches[pitches.size() / 2];
}

// ---- the voice --------------------------------------------------------------------------------------

// The attention heads that follow the text, per language, and how many frames a token usually takes
// (assets/laci_heads of the ZONOS3-Mini repository).
static zonos3_laci::LaciHeads reading_heads(const std::string & language) {
    zonos3_laci::LaciHeads h;
    if (language == "en") {
        h.heads = {{7, 14}, {7, 4}, {7, 11}, {7, 12}};
        h.frames_per_token = 3.4875;
    } else {
        h.heads = {{7, 14}, {7, 11}, {7, 4}, {3, 6}};
        h.frames_per_token = 3.3391;
    }
    return h;
}

struct take {
    std::vector<int32_t> codes;   // the silent rows of the prompt first, then what the voice said
    int end = -1;                 // the row where it stops
    int read = 0;                 // how far into the text it got, in stretches of 8 tokens
    bool complete = false;
};

// Turns the codes into sound on its own thread, as they arrive, and listens whether it is still the same voice.
class sound_builder {
public:
    sound_builder(const zac_model & decoder, int codebooks, double pitch)     // pitch 0: any voice will do
        : decoder_(decoder), codebooks_(codebooks), pitch_(pitch), worker_([this] { work(); }) {}
    ~sound_builder() { close(0); }

    void add(const std::vector<int32_t> & codes) {
        std::lock_guard<std::mutex> hold(lock_);
        codes_.insert(codes_.end(), codes.begin(), codes.end());
        wake_.notify_one();
    }
    bool another_voice() const { return another_voice_; }
    // The voice stopped at `end`. Returns the whole sound, or nothing when it could not be put together.
    samples finish(int end) {
        close(end);
        if (failed_) return {};
        audio_.resize(std::min(audio_.size(), (size_t) end * zac_samples_per_frame(decoder_)));
        return std::move(audio_);
    }

private:
    void close(int end) {
        {
            std::lock_guard<std::mutex> hold(lock_);
            if (!closed_) end_ = end;
            closed_ = true;
        }
        wake_.notify_one();
        if (worker_.joinable()) worker_.join();
    }
    void work() {
        const int batch = 64;                                           // the decoder's own favourite size
        for (;;) {
            std::vector<int32_t> codes;
            int until = 0;
            bool last = false;
            {
                std::unique_lock<std::mutex> hold(lock_);
                // Each codebook of a frame comes one row later than the one before, and the last rows may still be cut.
                auto ready = [this] { return (int) (codes_.size() / codebooks_) - codebooks_ - 4; };
                wake_.wait(hold, [&] { return closed_ || ready() >= stream_.n_done + batch; });
                last = closed_;
                until = last ? std::min(end_, (int) (codes_.size() / codebooks_) - codebooks_ + 1) : stream_.n_done + batch;
                codes = codes_;
            }
            const int rows = (int) (codes.size() / codebooks_);
            const size_t heard = audio_.size();
            if (until > stream_.n_done && !zac_stream_decode(decoder_, stream_, codes.data(), rows, until, audio_)) failed_ = true;
            if (last && end_ > 0 && !failed_ && !zac_stream_flush(decoder_, stream_, audio_)) failed_ = true;
            const size_t piece = (size_t) batch * zac_samples_per_frame(decoder_);      // about 4 seconds
            for (size_t at = heard; pitch_ > 0 && !failed_ && at < audio_.size(); at += piece) {
                const double now = usual_pitch(audio_.data() + at, std::min(piece, audio_.size() - at), decoder_.sample_rate);
                if (now > pitch_ * SAME_VOICE || (now > 0 && now < pitch_ / SAME_VOICE)) another_voice_ = true;
            }
            if (last || failed_) return;
        }
    }

    const zac_model & decoder_;
    const int codebooks_;
    const double pitch_;
    std::atomic<bool> another_voice_{false};
    zac_stream stream_;
    samples audio_;
    std::mutex lock_;
    std::condition_variable wake_;
    std::vector<int32_t> codes_;
    int end_ = 0;
    bool closed_ = false, failed_ = false;
    std::thread worker_;          // last: it starts when everything above is ready
};

struct engine {
    zonos3_model model;
    zac_model decoder;
    zonos3_steer_bundle controls;
    std::vector<ggml_threadpool_t> threads;
    bool model_ok = false, decoder_ok = false;

    explicit engine(const std::string & folder) {
        std::string error;
        if (!(model_ok = zonos3_model_load(model, (folder + "/backbone-ptq.gguf").c_str(), false)))
            throw request_error("a voz não abriu (backbone-ptq.gguf)");
        if (!(decoder_ok = zac_load(decoder, (folder + "/zac-q6k.gguf").c_str(), false)))
            throw request_error("a voz não abriu (zac-q6k.gguf)");
        if (!zonos3_steer_load(controls, (folder + "/steer.gguf").c_str(), model, error))
            throw request_error("a voz não abriu (steer.gguf): " + error);
        // The same threads for the whole run: speaking takes hundreds of short steps.
        for (ggml_backend_t backend : {model.backend, decoder.backend}) {
            ggml_threadpool_params params;
            ggml_threadpool_params_init(&params, threads_for_each());
            threads.push_back(ggml_threadpool_new(&params));
            ggml_backend_cpu_set_n_threads(backend, params.n_threads);
            ggml_backend_cpu_set_threadpool(backend, threads.back());
        }
    }
    ~engine() {
        if (decoder_ok) zac_free(decoder);
        if (model_ok) zonos3_model_free(model);
        for (ggml_threadpool_t pool : threads) ggml_threadpool_free(pool);
    }
    engine(const engine &) = delete;
    engine & operator=(const engine &) = delete;

    // One try. It stops by itself as soon as the reading goes wrong.
    take speak(const zonos3_prompt & prompt, const zonos3_steering & steering, const std::string & language, uint32_t seed,
               sound_builder & sound) {
        const zonos3_laci::LaciHeads heads = reading_heads(language);
        std::vector<zonos3_probe_readout> readings;
        zonos3_generate_features features;
        for (const auto & h : heads.heads) features.probe.heads.push_back({h.layer, h.head});
        if (!zonos3_locate_text_span(model, prompt.ids.data(), prompt.n_rows, features.probe.text_start, features.probe.text_len))
            throw request_error("não havia texto para falar");
        features.readouts = &readings;

        const int first = prompt.prefill_frames, codebooks = (int) model.hp.n_codebooks;
        zonos3_laci::Detector reader(features.probe.text_len, heads.frames_per_token, zonos3_laci::Config(), first);
        size_t seen = 0;
        bool lost = false;
        int stop = -1;
        take t;
        t.codes = zonos3_prefill_codes(model, prompt);
        sound.add(t.codes);
        auto follow = [&](int, const int32_t * row, int width) {
            if (row) sound.add(std::vector<int32_t>(row, row + width));
            for (; seen < readings.size() && !lost && stop < 0; ++seen) {
                const int at = first + (int) seen + 1;
                if (reader.observe(at, readings[seen].argmax)) lost = true;
                else if (reader.stop_row() && at >= *reader.stop_row() + codebooks + 2) stop = *reader.stop_row();
            }
            return !lost && stop < 0 && !sound.another_voice();
        };
        zonos3_sampling sampling;
        sampling.seed = seed;
        const int longest = 60 + (int) (features.probe.text_len * FRAMES_PER_TOKEN_MAX);
        if (zonos3_generate(model, prompt, longest, sampling, 1.0f, t.codes, t.end, true, nullptr, follow, &steering, &features) < 0)
            throw request_error("a voz falhou ao gerar a fala");
        follow(0, nullptr, 0);
        if (stop >= 0 && (t.end < 0 || t.end > stop)) t.end = stop;    // it had read everything and kept talking
        t.read = reader.frontier();
        t.complete = !lost && t.end >= 0 && !reader.on_eos(t.end) && !sound.another_voice();
        if (t.end < 0) t.end = (int) t.codes.size() / codebooks - codebooks + 1;
        return t;
    }

    // Speaks one text, trying again when the reading goes wrong.
    samples run(const json & job, double speed, int & tries, bool & complete) {
        const std::string text = job.at("texto").get<std::string>(), language = job.value("idioma", "pt");
        const uint32_t seed = job.value("semente", 1u);
        std::vector<float> voice = floats_from_base64(job.at("voz").get<std::string>());
        if (voice.size() != model.hp.speaker_dim) throw request_error("a voz escolhida não serve para este modelo");

        std::string error;
        zonos3_steering steering;
        std::optional<zonos3_steer_release_frames> release;
        const double unset = std::numeric_limits<double>::quiet_NaN();
        const auto doses = job.value("controles", std::map<std::string, double>());
        if (!zonos3_steer_request_release(&controls, unset, unset, unset, ZONOS3_FRAME_RATE, release, error) ||
            !zonos3_steer_resolve(controls, doses, {}, (int) utf8_length(text), ZONOS3_STEER_FRAMES_PER_CHAR, &voice, steering,
                                  error, release ? &*release : nullptr))
            throw request_error("ajuste de voz inválido: " + error);

        zonos3_prompt prompt;
        zonos3_prompt_options options;
        options.speaker_embedding = voice.data();
        if (!zonos3_build_prompt(model, text, options, prompt, &error)) throw request_error("o texto não serve para falar: " + error);

        const double pitch = job.value("tom", 0.0);
        take best;
        samples spoken;
        for (int n = 0; n < ATTEMPTS && !best.complete; ++n, ++tries) {
            // The last try stands whatever it sounds like: the whole text in an odd voice is better than half of it.
            sound_builder sound(decoder, (int) model.hp.n_codebooks, n + 1 < ATTEMPTS ? pitch : 0);
            take t = speak(prompt, steering, language, seed + 1000u * (uint32_t) n, sound);
            samples said = sound.finish(t.end);
            if (sound.another_voice()) t.complete = false;      // the last seconds are only heard now
            if (n && !t.complete && t.read <= best.read) continue;
            best = std::move(t);
            spoken = std::move(said);
        }
        if (!best.complete) complete = false;
        if (spoken.empty()) throw request_error("a voz falhou ao montar o áudio");
        spoken.erase(spoken.begin(), spoken.begin() + std::min(spoken.size(), (size_t) prompt.prefill_frames * zac_samples_per_frame(decoder)));
        const float gain = zac_output_gain(decoder, -1.0);
        for (float & v : spoken) v *= gain;
        zonos3_soft_limit(spoken.data(), spoken.size());
        return finish(spoken, decoder.sample_rate, speed);
    }
};

static json answer_to(const json & request) {
    const auto started = std::chrono::steady_clock::now();
    const std::string output = request.at("saida").get<std::string>();
    const double speed = request.value("velocidade", 1.0);
    engine voice(request.at("modelo").get<std::string>());
    const double loaded = seconds_since(started);
    const int rate = voice.decoder.sample_rate;

    samples audio((size_t) (LEAD_IN_S * rate), 0.0f);
    int tries = 0;
    bool complete = true;
    for (const auto & job : request.at("falas")) {
        if (tries) audio.insert(audio.end(), (size_t) (request.value("silencio", 0.5) * rate), 0.0f);
        const samples piece = voice.run(job, speed, tries, complete);
        audio.insert(audio.end(), piece.begin(), piece.end());
    }
    audio.insert(audio.end(), (size_t) (TAIL_S * rate), 0.0f);
    if (audio.size() < (size_t) rate) throw request_error("a voz não disse nada");
    if (!wav_pcm16_write((output + ".wav").c_str(), audio, rate)) throw request_error("não consegui gravar " + output + ".wav");
    const bool mp3 = write_mp3(output + ".mp3", audio, rate);
    return {{"ok", true}, {"versao", VERSION}, {"duracao_s", rounded((double) audio.size() / rate, 2)}, {"tentativas", tries},
            {"completa", complete}, {"mp3", mp3}, {"carregar_s", rounded(loaded, 1)}, {"total_s", rounded(seconds_since(started), 1)}};
}

int main(int argc, char ** argv) {
    if (argc > 1 && std::string(argv[1]) == "--versao") {
        printf("%s\n", VERSION);
        return 0;
    }
    // The engine prints its progress on stdout. Keep the real one for the answer and send the rest to stderr.
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    FILE * answer = _fdopen(_dup(_fileno(stdout)), "wb");
    _dup2(_fileno(stderr), _fileno(stdout));
#else
    FILE * answer = fdopen(dup(fileno(stdout)), "wb");
    dup2(fileno(stderr), fileno(stdout));
#endif
    json result;
    try {
#if defined(__x86_64__)
        if (!__builtin_cpu_supports("avx2") || !__builtin_cpu_supports("fma"))
            throw request_error("esta voz precisa de um processador com AVX2 (de 2013 para cá)");
#endif
        result = answer_to(json::parse(std::string(std::istreambuf_iterator<char>(std::cin), {})));
    } catch (const json::exception & error) {
        result = {{"ok", false}, {"erro", std::string("pedido inválido: ") + error.what()}};
    } catch (const std::exception & error) {
        result = {{"ok", false}, {"erro", error.what()}};
    }
    fprintf(answer, "%s\n", result.dump().c_str());
    fclose(answer);
    return result["ok"].get<bool>() ? 0 : 1;
}

// Portable layout, sampling and timestamp rules shared with luo/preview_image.py.
#pragma once
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <set>
#include <string>
#include <utility>
#include <vector>

struct Picture {
    unsigned w, h;
    std::vector<uint8_t> bgr;
};

struct Sheet {
    unsigned cols, cw, ch, gap;
    Picture image;

    Sheet(unsigned n, unsigned w, unsigned h, bool video) : cols(1), gap(video ? 6 : 8) {
        double best = -1, scale = 1;
        for (unsigned c = 1; c <= n; ++c) {
            if (!video && c != (n == 4 ? 2 : std::min(n, 3u))) continue;
            const unsigned rows = (n+c-1)/c;
            const double ratio = std::min((1280.0-gap*(c-1))/c/w, (1280.0-gap*(rows-1))/rows/h);
            const double score = ratio * (1 - .02*(rows*c-n));
            if (score > best) {
                best = score;
                cols = c;
                scale = std::min(1.0, ratio);
            }
        }
        cw = std::max(1u, unsigned(w*scale+(video ? 0 : .5)));
        ch = std::max(1u, unsigned(h*scale+(video ? 0 : .5)));
        image.w = cols*(cw+gap)-gap;
        image.h = ((n+cols-1)/cols)*(ch+gap)-gap;
        image.bgr.assign(size_t(image.w)*image.h*3, video ? 0 : 128);
    }

    void put(unsigned i, const Picture& cell, int seconds = -1) {
        const unsigned x = i%cols*(cw+gap), y = i/cols*(ch+gap);
        for (unsigned r = 0; r < ch; ++r) {
            const auto from = cell.bgr.data()+size_t(r)*cw*3;
            std::copy_n(from, cw*3, image.bgr.data()+(size_t(y+r)*image.w+x)*3);
        }
        if (seconds < 0) return;
        static const char* glyphs[] = {"75557","26227","71747","71717","55711","74717",
                                       "74757","71111","75757","75717","02020"};
        const auto label = std::to_string(seconds/60)+":"+(seconds%60 < 10 ? "0" : "")+std::to_string(seconds%60);
        const unsigned width = unsigned(label.size())*4+3;
        const unsigned u = std::max(1u, std::min({5u,std::max(cw,ch)/86,cw/width,ch/9}));
        for (unsigned r = 0; r < std::min(9*u, ch); ++r) {
            for (unsigned c = 0; c < std::min(width*u, cw); ++c) {
                const int row = int(r/u)-2, col = int(c/u)-2;
                bool ink = false;
                if (row >= 0 && row < 5 && col >= 0 && col%4 < 3 && size_t(col/4) < label.size()) {
                    const char chLabel = label[col/4];
                    ink = ((glyphs[chLabel == ':' ? 10 : chLabel-'0'][row]-'0') & (4 >> (col%4))) != 0;
                }
                auto p = image.bgr.data()+(size_t(y+ch-std::min(ch,9*u)+r)*image.w+x+c)*3;
                for (int k = 0; k < 3; ++k) p[k] = ink ? 255 : uint8_t(p[k]*.22);
            }
        }
    }
};

inline unsigned ceiling(double seconds) {
    return seconds <= 5 ? 6 : seconds <= 15 ? 9 : seconds <= 60 ? 18 : seconds <= 180 ? 27 : 36;
}

inline std::vector<unsigned> scanOrder(unsigned n) {
    std::vector<unsigned> order{0, n-1};
    std::vector<std::pair<unsigned,unsigned>> spans{{0,n-1}};
    for (size_t i = 0; i < spans.size(); ++i) {
        const auto [lo,hi] = spans[i];
        if (hi-lo < 2) continue;
        const unsigned mid = (lo+hi)/2;
        order.push_back(mid);
        spans.emplace_back(lo,mid);
        spans.emplace_back(mid,hi);
    }
    return order;
}

struct Moment {
    int64_t at;
    Picture image, tiny;
    double change;
};

inline double difference(const Moment& a, const Moment& b) {
    int sum = 0, peak = 0;
    for (unsigned i = 0; i < 192; i += 3) {
        int light = 0;
        for (unsigned c = 0; c < 3; ++c) {
            const int delta = a.tiny.bgr[i+c]-b.tiny.bgr[i+c];
            sum += std::abs(delta);
            light += delta;
        }
        peak = std::max(peak, std::abs(light));
    }
    return std::max(sum/192., peak*.625/3);
}

using Selection = std::vector<const Moment*>;
inline Selection choose(const Selection& frames, unsigned limit) {
    if (frames.size() <= limit) return frames;
    Selection picked{frames.front(),frames.back()};
    while (picked.size() < limit) {
        double best = 0;
        const Moment* next = nullptr;
        for (auto f : frames) {
            int64_t gap = INT64_MAX;
            for (auto p : picked) gap = std::min(gap,std::abs(p->at-f->at));
            if (!gap) continue;
            bool duplicate = false;
            for (auto p : picked)
                if (std::abs(p->at-f->at) == gap && difference(*p,*f) < 5) duplicate = true;
            const double score = double(gap)*(1+std::min(4., f->change/18))*(duplicate ? .25 : 1);
            if (score > best) { best = score; next = f; }
        }
        if (!next) break;
        picked.push_back(next);
    }
    std::sort(picked.begin(), picked.end(), [](auto a, auto b){return a->at < b->at;});
    return picked;
}

inline Selection selectMoments(std::vector<Moment>& samples, unsigned limit) {
    std::sort(samples.begin(),samples.end(),[](const auto& a,const auto& b){return a.at < b.at;});
    Selection frames;
    for (size_t i = 0; i < samples.size(); ++i) {
        auto& f = samples[i];
        f.change = i ? difference(f,samples[i-1]) : 0;
        if (!i || (f.at > frames.back()->at && difference(f,*frames.back()) >= 5)) frames.push_back(&f);
    }
    if (frames.size() > 1) frames.back() = &samples.back();
    return choose(frames,limit);
}

inline std::vector<unsigned> animationPicks(const std::vector<uint64_t>& ends, bool look) {
    const unsigned n = unsigned(ends.size());
    auto at = [&](uint64_t t) { return unsigned(std::upper_bound(ends.begin(),ends.end(),t)-ends.begin()); };
    if (n == 1) return {0};
    if (look) return {0,at(ends.back()/2),n-1};
    const unsigned cells = n >= 9 ? 9 : n >= 6 ? 6 : n >= 4 ? 4 : n;
    std::set<unsigned> indices{0,n-1};
    for (unsigned k = 1; k < cells-1; ++k) indices.insert(at(ends.back()*k/(cells-1)));
    while (indices.size() < cells) {
        unsigned widest = 0, prev = 0, mid = 0;
        for (unsigned i : indices) {
            if (i-prev > widest) { widest = i-prev; mid = (prev+i)/2; }
            prev = i;
        }
        indices.insert(mid);
    }
    return {indices.begin(),indices.end()};
}

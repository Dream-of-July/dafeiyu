// Windows codecs run in a separate capability-free AppContainer, with byte
// streams as the only inputs and outputs.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <wincodec.h>
#include <mfapi.h>
#include <mfidl.h>
#include <mfreadwrite.h>
#include <propvarutil.h>
#include <shlwapi.h>
#include <wrl/client.h>

#include <algorithm>
#include <cstdio>
#include <cstdint>
#include <cwchar>
#include <utility>
#include <vector>

#include "picture.h"
#include "sheets.h"

using Microsoft::WRL::ComPtr;
constexpr DWORD MaxInput = 48 * 1024 * 1024;
constexpr DWORD MaxJpeg = 1024 * 1024;
constexpr ULONGLONG ReadTime = 14000;  // media.py sets the scan and render budgets below its hard timeout.
constexpr ULONGLONG RenderTime = 17000;
constexpr DWORD FirstVideo = static_cast<DWORD>(MF_SOURCE_READER_FIRST_VIDEO_STREAM);
constexpr DWORD AllStreams = static_cast<DWORD>(MF_SOURCE_READER_ALL_STREAMS);
constexpr DWORD MediaSource = static_cast<DWORD>(MF_SOURCE_READER_MEDIASOURCE);
static const char* stage = "initialize";

static void check(HRESULT result) {
    if (FAILED(result)) throw result;
}

static void require(bool valid) {
    if (!valid) throw E_INVALIDARG;
}

static void write(const void* bytes, DWORD size) {
    DWORD written;
    require(WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), bytes, size, &written, nullptr) && written == size);
}

static void number(DWORD value) {
    const BYTE bytes[] = {BYTE(value >> 24), BYTE(value >> 16), BYTE(value >> 8), BYTE(value)};
    write(bytes, sizeof bytes);
}

static ComPtr<IStream> input() {
    HANDLE handle = GetStdHandle(STD_INPUT_HANDLE);
    LARGE_INTEGER length;
    require(GetFileSizeEx(handle, &length) && length.QuadPart >= 24 && length.QuadPart <= MaxInput);
    std::vector<BYTE> bytes(size_t(length.QuadPart));
    DWORD count;
    require(ReadFile(handle, bytes.data(), DWORD(bytes.size()), &count, nullptr) && count == bytes.size());
    ComPtr<IStream> stream;
    stream.Attach(SHCreateMemStream(bytes.data(), count));
    require(stream.Get() != nullptr);
    return stream;
}

static Picture raster(IWICImagingFactory* factory, IWICBitmapSource* source, UINT orientation, UINT limit, bool shortSide = false) {
    UINT width, height;
    check(source->GetSize(&width, &height));
    // As on macOS, see luo/preview_image.py.
    require(width && height && width <= 30000 && height <= 30000 && uint64_t(width) * height <= 120'000'000);
    WICPixelFormatGUID format;
    check(source->GetPixelFormat(&format));
    // Photos and video frames. Scaling them first lets the JPEG decoder skip most of the work. Any other format may
    // have transparent pixels, and the colour hidden under those must not reach the scaler.
    const bool opaque = format == GUID_WICPixelFormat24bppBGR || format == GUID_WICPixelFormat32bppBGR
        || format == GUID_WICPixelFormat8bppGray || format == GUID_WICPixelFormat32bppCMYK;
    const UINT channels = opaque ? 3 : 4;
    ComPtr<IWICBitmapSource> picture = source;
    const auto convert = [&] {
        ComPtr<IWICFormatConverter> converter;
        check(factory->CreateFormatConverter(&converter));
        check(converter->Initialize(picture.Get(), opaque ? GUID_WICPixelFormat24bppBGR : GUID_WICPixelFormat32bppPBGRA,
            WICBitmapDitherTypeNone, nullptr, 0, WICBitmapPaletteTypeCustom));
        picture = converter;
    };
    if (!opaque) convert();
    const UINT edge = shortSide ? std::min(width,height) : std::max(width,height);
    require(!shortSide || edge > limit);
    if (edge > limit) {
        width = (std::max)(1u, width * limit / edge);
        height = (std::max)(1u, height * limit / edge);
        ComPtr<IWICBitmapScaler> scaler;
        check(factory->CreateBitmapScaler(&scaler));
        check(scaler->Initialize(picture.Get(), width, height, WICBitmapInterpolationModeFant));
        picture = scaler;
    }
    if (opaque) convert();
    std::vector<BYTE> pixels(size_t(width) * height * channels);
    check(picture->CopyPixels(nullptr, width * channels, UINT(pixels.size()), pixels.data()));
    pixels = upright(pixels, width, height, channels, orientation);
    if (orientation > 4) std::swap(width, height);

    return {width,height,std::move(pixels)};
}

static std::vector<BYTE> encode_jpeg(IWICImagingFactory* factory, const Picture& image) {
    const auto& [width,height,pixels] = image;
    ComPtr<IStream> output;
    check(CreateStreamOnHGlobal(nullptr, TRUE, &output));
    ComPtr<IWICBitmapEncoder> encoder;
    check(factory->CreateEncoder(GUID_ContainerFormatJpeg, nullptr, &encoder));
    check(encoder->Initialize(output.Get(), WICBitmapEncoderNoCache));
    ComPtr<IWICBitmapFrameEncode> frame;
    ComPtr<IPropertyBag2> properties;
    check(encoder->CreateNewFrame(&frame, &properties));
    check(frame->Initialize(properties.Get()));
    check(frame->SetSize(width, height));
    WICPixelFormatGUID target = GUID_WICPixelFormat24bppBGR;
    check(frame->SetPixelFormat(&target));
    require(target == GUID_WICPixelFormat24bppBGR);
    check(frame->WritePixels(height, width * 3, UINT(pixels.size()), const_cast<BYTE*>(pixels.data())));
    check(frame->Commit());
    check(encoder->Commit());

    STATSTG info;
    check(output->Stat(&info, STATFLAG_NONAME));
    require(info.cbSize.QuadPart > 0 && info.cbSize.QuadPart <= MaxJpeg);
    check(output->Seek({}, STREAM_SEEK_SET, nullptr));
    std::vector<BYTE> bytes(info.cbSize.LowPart);
    ULONG count;
    check(output->Read(bytes.data(), ULONG(bytes.size()), &count));
    require(count == bytes.size());
    return bytes;
}

static void jpeg(IWICImagingFactory* factory, const Picture& image) {
    const auto bytes = encode_jpeg(factory,image);
    number(DWORD(bytes.size()));
    write(bytes.data(), DWORD(bytes.size()));
}

static UINT photo_orientation(IWICBitmapDecoder* decoder, IWICBitmapFrameDecode* frame) {
    // The HEIF decoder of Windows turns the pixels itself, so its tag must not turn them again.
    GUID container;
    ComPtr<IWICMetadataQueryReader> metadata;
    if (FAILED(decoder->GetContainerFormat(&container))
        || (container != GUID_ContainerFormatJpeg && container != GUID_ContainerFormatTiff)
        || FAILED(frame->GetMetadataQueryReader(&metadata))) return 1;
    PROPVARIANT value{};
    UINT orientation = 1;
    if (SUCCEEDED(metadata->GetMetadataByName(L"System.Photo.Orientation", &value)) && value.vt == VT_UI2
        && value.uiVal >= 1 && value.uiVal <= 8) orientation = value.uiVal;
    PropVariantClear(&value);
    return orientation;
}

static Picture resize(IWICImagingFactory* factory, const Picture& src, UINT w, UINT h) {
    ComPtr<IWICBitmap> bitmap;
    check(factory->CreateBitmapFromMemory(src.w,src.h,GUID_WICPixelFormat24bppBGR,
        src.w*3,UINT(src.bgr.size()),const_cast<BYTE*>(src.bgr.data()),&bitmap));
    ComPtr<IWICBitmapScaler> scaler;
    check(factory->CreateBitmapScaler(&scaler));
    check(scaler->Initialize(bitmap.Get(),w,h,WICBitmapInterpolationModeFant));
    Picture result{w,h,std::vector<BYTE>(size_t(w)*h*3)};
    check(scaler->CopyPixels(nullptr,w*3,UINT(result.bgr.size()),result.bgr.data()));
    return result;
}

static UINT field(IWICMetadataQueryReader* reader, LPCWSTR key, UINT fallback) {
    if (!reader) return fallback;
    PROPVARIANT v{};
    if (SUCCEEDED(reader->GetMetadataByName(key,&v))) {
        if (v.vt == VT_UI1) fallback = v.bVal;
        if (v.vt == VT_UI2) fallback = v.uiVal;
    }
    PropVariantClear(&v);
    return fallback;
}

static void animation(IWICImagingFactory* factory, IWICBitmapDecoder* decoder, bool look) {
    UINT n, w, h;
    check(decoder->GetFrameCount(&n));
    require(n && n <= 3000 && (look || n > 1));
    GUID type;
    check(decoder->GetContainerFormat(&type));
    bool gif = type == GUID_ContainerFormatGif;
    ComPtr<IWICBitmapFrameDecode> first;
    check(decoder->GetFrame(0,&first));
    check(first->GetSize(&w,&h));
    if (gif) {
        ComPtr<IWICMetadataQueryReader> meta;
        check(decoder->GetMetadataQueryReader(&meta));
        w = field(meta.Get(),L"/logscrdesc/Width",w);
        h = field(meta.Get(),L"/logscrdesc/Height",h);
    }
    require(w && h && w <= 30000 && h <= 30000 && uint64_t(w)*h <= 32'000'000);
    std::vector<uint64_t> ends;
    uint64_t total = 0;
    for (UINT i = 0; i < n; ++i) {
        ComPtr<IWICBitmapFrameDecode> frame;
        check(decoder->GetFrame(i,&frame));
        ComPtr<IWICMetadataQueryReader> meta;
        frame->GetMetadataQueryReader(&meta);
        UINT delay = field(meta.Get(),L"/grctlext/Delay",10);
        ends.push_back(total += delay < 2 ? 10 : delay);
    }
    auto picks = animationPicks(ends,look);
    Sheet sheet(UINT(picks.size()),w,h,false);
    if (look) { number(w); number(h); } else number(UINT(picks.size()));
    Picture canvas{w,h,std::vector<BYTE>(size_t(w)*h*3,255)};
    size_t shown = 0;
    uint64_t decoded = 0;
    for (UINT i = 0; i < n; ++i) {
        if (!gif && i != picks[shown]) continue;
        ComPtr<IWICBitmapFrameDecode> frame;
        check(decoder->GetFrame(i,&frame));
        ComPtr<IWICMetadataQueryReader> meta;
        frame->GetMetadataQueryReader(&meta);
        UINT fw, fh;
        check(frame->GetSize(&fw,&fh));
        const UINT x = gif ? field(meta.Get(),L"/imgdesc/Left",0) : 0;
        const UINT y = gif ? field(meta.Get(),L"/imgdesc/Top",0) : 0;
        const UINT disposal = gif ? field(meta.Get(),L"/grctlext/Disposal",0) : 2;
        require(fw && fh && fw <= w && fh <= h && x <= w-fw && y <= h-fh);
        decoded += uint64_t(fw)*fh;
        require(decoded <= 256'000'000);
        auto previous = disposal == 3 ? canvas.bgr : std::vector<BYTE>{};
        ComPtr<IWICFormatConverter> converter;
        check(factory->CreateFormatConverter(&converter));
        check(converter->Initialize(frame.Get(),GUID_WICPixelFormat32bppPBGRA,
            WICBitmapDitherTypeNone,nullptr,0,WICBitmapPaletteTypeCustom));
        std::vector<BYTE> pixels(size_t(fw)*fh*4);
        check(converter->CopyPixels(nullptr,fw*4,UINT(pixels.size()),pixels.data()));
        for (UINT r = 0; r < fh; ++r) for (UINT c = 0; c < fw; ++c) {
            auto src = pixels.data()+(size_t(r)*fw+c)*4;
            auto dst = canvas.bgr.data()+(size_t(y+r)*w+x+c)*3;
            for (int k = 0; k < 3; ++k) dst[k] = BYTE(std::min(255,src[k]+dst[k]*(255-src[3])/255));
        }
        while (shown < picks.size() && picks[shown] == i) {
            if (look) {
                const auto reduced = resize(factory,canvas,17,16);
                BYTE gray[272];
                for (UINT j = 0; j < 272; ++j) {
                    const auto p = reduced.bgr.data()+j*3;
                    gray[j] = BYTE((29*p[0]+150*p[1]+77*p[2]+128)/256);
                }
                write(gray,sizeof gray);
            } else {
                sheet.put(UINT(shown),resize(factory,canvas,sheet.cw,sheet.ch));
            }
            ++shown;
        }
        if (shown == picks.size()) break;
        if (disposal == 3) canvas.bgr.swap(previous);
        if (disposal == 2) {
            for (UINT r = 0; r < fh; ++r)
                std::fill_n(canvas.bgr.data()+(size_t(y+r)*w+x)*3,fw*3,255);
        }
    }
    if (!look) jpeg(factory,sheet.image);
}

#include "jp2.h"

static void still(IWICImagingFactory* factory, IStream* stream, const wchar_t* operation) {
    ComPtr<IWICBitmapDecoder> decoder;
    const auto status = factory->CreateDecoderFromStream(stream, nullptr, WICDecodeMetadataCacheOnDemand, &decoder);
    const bool narrow = !wcscmp(operation,L"short");
    if (status == WINCODEC_ERR_COMPONENTNOTFOUND && (narrow || !wcscmp(operation,L"still"))) {
        static constexpr BYTE signature[] = {0,0,0,12,'j','P',' ',' ',13,10,135,10};
        BYTE header[sizeof signature];
        if (jp2Seek(0, stream) && jp2Read(header, sizeof header, stream) == sizeof header &&
                std::equal(header, header + sizeof header, signature)) {
            auto bitmap = jp2Bitmap(factory, stream);
            return jpeg(factory, raster(factory,bitmap.Get(),1,narrow ? 768 : 1280,narrow));
        }
    }
    check(status);
    ComPtr<IWICBitmapFrameDecode> frame;
    if (!wcscmp(operation,L"grid") || !wcscmp(operation,L"look"))
        return animation(factory,decoder.Get(),!wcscmp(operation,L"look"));
    check(decoder->GetFrame(0, &frame));
    jpeg(factory, raster(factory,frame.Get(),photo_orientation(decoder.Get(),frame.Get()),narrow ? 768 : 1280,narrow));
}

static ComPtr<IMFSample> sample_at(IMFSourceReader* reader, LONGLONG tick, ULONGLONG until, bool needPicture) {
    stage = "seek";
    require(needPicture || GetTickCount64() < until);
    PROPVARIANT time{};
    time.vt = VT_I8;
    time.hVal.QuadPart = tick;
    check(reader->SetCurrentPosition(GUID_NULL, time));
    DWORD flags = 0;
    stage = "read sample";
    // A seek can first deliver a media-type change without a sample.
    auto nearest = read_on<ComPtr<IMFSample>>(tick, [&](ComPtr<IMFSample>& sample, LONGLONG& timestamp) {
        check(reader->ReadSample(FirstVideo, 0, nullptr, &flags, &timestamp, &sample));
        if (flags & MF_SOURCE_READERF_ERROR) throw E_FAIL;
        return (flags & MF_SOURCE_READERF_ENDOFSTREAM) != 0;
    }, [&] { return GetTickCount64() >= until; }, needPicture);
    if (!nearest) std::fprintf(stderr, "source reader flags=0x%08lX\n", flags);
    require(nearest.Get() != nullptr);
    return nearest;
}

// Decoders work in blocks of 16 pixels and store more than the picture. This is the part to show.
static MFVideoArea shown_area(IMFSourceReader* reader, IMFMediaType* type, UINT32 width, UINT32 height) {
    for (const GUID& key : {MF_MT_MINIMUM_DISPLAY_APERTURE, MF_MT_GEOMETRIC_APERTURE}) {
        MFVideoArea area{};
        UINT32 size = 0;
        if (FAILED(type->GetBlob(key, reinterpret_cast<UINT8*>(&area), sizeof area, &size)) || size != sizeof area) continue;
        const int64_t left = area.OffsetX.value, top = area.OffsetY.value;
        if (left >= 0 && top >= 0 && area.Area.cx > 0 && area.Area.cy > 0
            && left + area.Area.cx <= width && top + area.Area.cy <= height) return area;
    }
    // Without a note about it, the file itself says how large the picture is.
    ComPtr<IMFMediaType> native;
    UINT32 across = 0, down = 0;
    if (FAILED(reader->GetNativeMediaType(FirstVideo, 0, &native))
        || FAILED(MFGetAttributeSize(native.Get(), MF_MT_FRAME_SIZE, &across, &down))
        || !across || across > width || width - across >= 16) across = width;
    if (!down || down > height || height - down >= 16) down = height;
    MFVideoArea area{};
    area.Area.cx = LONG(across);
    area.Area.cy = LONG(down);
    return area;
}

static Picture video_frame(IWICImagingFactory* factory, IMFSample* sample, UINT32 width, UINT32 height, LONG stride,
                        const MFVideoArea& area, UINT orientation, UINT limit) {
    stage = "read bitmap layout";
    ComPtr<IMFMediaBuffer> buffer;
    check(sample->ConvertToContiguousBuffer(&buffer));
    DWORD pitch = DWORD(stride < 0 ? -int64_t(stride) : stride);
    require(pitch >= width * 4 && pitch <= 16384);
    const UINT32 left = UINT32(area.OffsetX.value), top = UINT32(area.OffsetY.value);
    const UINT32 across = UINT32(area.Area.cx), down = UINT32(area.Area.cy);
    std::vector<BYTE> pixels(size_t(across) * down * 4);
    BYTE* bytes;
    DWORD count;
    check(buffer->Lock(&bytes, nullptr, &count));
    if (uint64_t(pitch) * (height - 1) + width * 4 <= count) {
        for (UINT32 y = 0; y < down; ++y) {
            const UINT32 source = stride < 0 ? height - 1 - (top + y) : top + y;
            CopyMemory(pixels.data() + size_t(y) * across * 4, bytes + size_t(source) * pitch + size_t(left) * 4, across * 4);
        }
    } else {
        std::fprintf(stderr, "unexpected bitmap layout: %lu x %lu, stride %ld, %lu bytes\n",
            static_cast<unsigned long>(width), static_cast<unsigned long>(height), stride, count);
        buffer->Unlock();
        throw E_INVALIDARG;
    }
    check(buffer->Unlock());
    ComPtr<IWICBitmap> bitmap;
    stage = "convert video frame";
    check(factory->CreateBitmapFromMemory(across, down, GUID_WICPixelFormat32bppBGR, across * 4,
        DWORD(pixels.size()), pixels.data(), &bitmap));
    return raster(factory,bitmap.Get(),orientation,limit);
}

// Phones store an upright clip lying on its side and note the turn, counted against the clock.
static UINT video_orientation(IMFSourceReader* reader, UINT32 width, UINT32 height) {
    ComPtr<IMFMediaType> native;
    UINT32 turn, storedWidth, storedHeight;
    if (FAILED(reader->GetNativeMediaType(FirstVideo, 0, &native))
        || FAILED(native->GetUINT32(MF_MT_VIDEO_ROTATION, &turn))) return 1;
    if (turn == MFVideoRotationFormat_180) return 3;
    if (turn != MFVideoRotationFormat_90 && turn != MFVideoRotationFormat_270) return 1;
    // Not needed any more if this version of Windows already turned the frame.
    if (SUCCEEDED(MFGetAttributeSize(native.Get(), MF_MT_FRAME_SIZE, &storedWidth, &storedHeight))
        && (storedWidth > storedHeight) != (width > height)) return 1;
    return turn == MFVideoRotationFormat_90 ? 6 : 8;
}

static void video_frames(IWICImagingFactory* factory, IStream* stream, ULONGLONG started, ULONGLONG budget, ULONGLONG render, bool film) {
    stage = "create media reader";
    ComPtr<IMFByteStream> inputBytes;
    check(MFCreateMFByteStreamOnStream(stream, &inputBytes));
    ComPtr<IMFAttributes> attributes;
    check(MFCreateAttributes(&attributes, 3));
    check(attributes->SetUINT32(MF_SOURCE_READER_ENABLE_VIDEO_PROCESSING, TRUE));
    check(attributes->SetUINT32(MF_READWRITE_DISABLE_CONVERTERS, FALSE));
    check(attributes->SetUINT32(MF_SOURCE_READER_DISABLE_DXVA, TRUE));
    ComPtr<IMFSourceResolver> resolver;
    check(MFCreateSourceResolver(&resolver));
    MF_OBJECT_TYPE resolved;
    ComPtr<IUnknown> object;
    check(resolver->CreateObjectFromByteStream(inputBytes.Get(), L"fixture.mp4",
        MF_RESOLUTION_MEDIASOURCE | MF_RESOLUTION_DISABLE_LOCAL_PLUGINS, nullptr, &resolved, &object));
    ComPtr<IMFMediaSource> source;
    check(object.As(&source));
    ComPtr<IMFSourceReader> reader;
    check(MFCreateSourceReaderFromMediaSource(source.Get(), attributes.Get(), &reader));
    check(reader->SetStreamSelection(AllStreams, FALSE));
    check(reader->SetStreamSelection(FirstVideo, TRUE));
    ComPtr<IMFMediaType> type;
    check(MFCreateMediaType(&type));
    check(type->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Video));
    check(type->SetGUID(MF_MT_SUBTYPE, MFVideoFormat_RGB32));
    check(reader->SetCurrentMediaType(FirstVideo, nullptr, type.Get()));

    stage = "read duration";
    PROPVARIANT duration{};
    check(reader->GetPresentationAttribute(MediaSource, MF_PD_DURATION, &duration));
    ULONGLONG ticks = duration.vt == VT_UI8 ? duration.uhVal.QuadPart : 0;
    PropVariantClear(&duration);
    require(ticks > 0 && ticks <= 3'600ULL * 10'000'000);
    auto extract = [&](IMFSample* sample, UINT edge) {
        stage = "read frame format";
        type.Reset();
        check(reader->GetCurrentMediaType(FirstVideo, &type));
        GUID format;
        check(type->GetGUID(MF_MT_SUBTYPE, &format));
        require(format == MFVideoFormat_RGB32);
        UINT32 width, height, pitch;
        check(MFGetAttributeSize(type.Get(), MF_MT_FRAME_SIZE, &width, &height));
        require(width && height && width <= 4096 && height <= 4096 && uint64_t(width) * height <= 4096 * 2304);
        LONG stride;
        if (SUCCEEDED(type->GetUINT32(MF_MT_DEFAULT_STRIDE, &pitch))) {
            stride = LONG(pitch);
        } else {
            check(MFGetStrideForBitmapInfoHeader(MFVideoFormat_RGB32.Data1, width, &stride));
        }
        const MFVideoArea area = shown_area(reader.Get(), type.Get(), width, height);
        return video_frame(factory, sample, width, height, stride, area,
                    video_orientation(reader.Get(), UINT32(area.Area.cx), UINT32(area.Area.cy)),edge);
    };
    if (!film) {
        number(DWORD((ticks + 9'999'999) / 10'000'000));
        unsigned taken = 0, written = 0;
        for (const unsigned position : {10, 50, 85}) {
            if (taken && GetTickCount64() >= started + budget) break;
            const auto until = started + budget * ++taken / 3;
            std::vector<BYTE> bytes;
            try {
                auto sample = sample_at(reader.Get(), LONGLONG(ticks * position / 100), until, !written);
                bytes = encode_jpeg(factory, extract(sample.Get(),1280));
            } catch (HRESULT) {
                // A failed seek does not invalidate the pictures already written.
                continue;
            }
            number(DWORD(bytes.size()));
            write(bytes.data(), DWORD(bytes.size()));
            ++written;
        }
        require(written != 0);
        return;
    }
    const double seconds = double(ticks)/10'000'000;
    const unsigned limit = ceiling(seconds);
    const unsigned scans = std::min(144u,std::max(limit*3,unsigned(std::ceil(seconds*3))));
    std::vector<Moment> samples;
    const auto until = started + budget;
    bool attempted = false;
    for (unsigned i : scanOrder(scans)) {
        if (attempted && GetTickCount64() >= until) break;
        attempted = true;
        const LONGLONG wanted = i ? LONGLONG(ticks*(2*i+1)/(2*scans)) : 0;
        try {
            auto sample = sample_at(reader.Get(),wanted,until,samples.empty());
            LONGLONG actual;
            check(sample->GetSampleTime(&actual));
            if (actual < 0 || ULONGLONG(actual) >= ticks) continue;
            auto picture = extract(sample.Get(),scans > 36 ? 640 : 1280);
            auto tiny = resize(factory,picture,8,8);
            samples.push_back({actual,std::move(picture),std::move(tiny),0});
        } catch (HRESULT) {
            // Some codecs cannot seek to the final fraction of a second.
        }
    }
    require(!samples.empty());
    auto picked = selectMoments(samples,limit);
    // Finish the one-page selection first. If drawing the larger plans would
    // consume the output reserve, return the smaller complete selection.
    const unsigned pages = (unsigned(picked.size())+11)/12;
    using Page = std::pair<unsigned,std::vector<BYTE>>;
    std::vector<std::vector<Page>> plans;
    for (unsigned size = 1; size <= pages; ++size) {
        const auto list = choose(picked,size*12);
        std::vector<Page> plan;
        for (unsigned page = 0; page < size; ++page) {
            if (size > 1 && GetTickCount64() >= started + render) break;
            const unsigned start = page*unsigned(list.size())/size;
            const unsigned count = (page+1)*unsigned(list.size())/size-start;
            require(count && count <= 12);
            Sheet sheet(count,list[start]->image.w,list[start]->image.h,true);
            unsigned i = 0;
            for (; i < count; ++i) {
                if (size > 1 && GetTickCount64() >= started + render) break;
                auto f = list[start+i];
                sheet.put(i,resize(factory,f->image,sheet.cw,sheet.ch),int(f->at/10'000'000));
            }
            if (i != count || (size > 1 && GetTickCount64() >= started + render)) break;
            plan.emplace_back(count,encode_jpeg(factory,sheet.image));
        }
        if (plan.size() != size) break;
        plans.push_back(std::move(plan));
    }
    number(std::max(1u,unsigned(std::round(seconds))));
    number(DWORD(plans.size()));
    for (auto plan = plans.rbegin(); plan != plans.rend(); ++plan) {
        for (const auto& [count, bytes] : *plan) {
            number(count);
            number(DWORD(bytes.size()));
            write(bytes.data(), DWORD(bytes.size()));
        }
    }

}

int wmain(int argc, wchar_t** argv) {
    const ULONGLONG started = GetTickCount64();
    if (argc < 2 || argc > 4) return 1;
    const bool movie = !wcscmp(argv[1], L"video") || !wcscmp(argv[1], L"film");
    ULONGLONG budget = ReadTime, render = RenderTime;
    for (int i = 2; i < argc; ++i) {
        if (!movie || !*argv[i] || wcsspn(argv[i], L"0123456789") != wcslen(argv[i])
                || wcslen(argv[i]) > 5) return 1;
        (i == 2 ? budget : render) = wcstoul(argv[i], nullptr, 10);
    }
    if (budget > ReadTime || render > RenderTime || render < budget) return 1;
    if (FAILED(CoInitializeEx(nullptr, COINIT_MULTITHREADED))) return 1;
    int result = 1;
    try {
        ComPtr<IWICImagingFactory> factory;
        check(CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER,
            IID_PPV_ARGS(factory.GetAddressOf())));
        auto stream = input();
        if (!wcscmp(argv[1], L"still") || !wcscmp(argv[1],L"short")
                || !wcscmp(argv[1],L"grid") || !wcscmp(argv[1],L"look")) {
            still(factory.Get(), stream.Get(),argv[1]);
        } else if (movie) {
            check(MFStartup(MF_VERSION, MFSTARTUP_NOSOCKET));
            try {
                video_frames(factory.Get(), stream.Get(), started, budget, render, !wcscmp(argv[1],L"film"));
            } catch (...) {
                MFShutdown();
                throw;
            }
            MFShutdown();
        } else {
            throw E_INVALIDARG;
        }
        result = 0;
    } catch (HRESULT failure) {
        std::fprintf(stderr, "%s: 0x%08lX\n", stage, static_cast<unsigned long>(failure));
        result = failure;
    } catch (...) {
        // Decoder inputs are untrusted. Do not include their contents in logs.
    }
    CoUninitialize();
    return result;
}

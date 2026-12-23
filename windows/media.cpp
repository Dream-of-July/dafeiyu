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

using Microsoft::WRL::ComPtr;
constexpr DWORD MaxInput = 48 * 1024 * 1024;
constexpr DWORD MaxJpeg = 1024 * 1024;
constexpr ULONGLONG ReadTime = 6000;  // Of the 8 seconds that media.py waits.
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

static void jpeg(IWICImagingFactory* factory, IWICBitmapSource* source, UINT orientation) {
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
    const UINT edge = (std::max)(width, height);
    if (edge > 1280) {
        width = (std::max)(1u, width * 1280 / edge);
        height = (std::max)(1u, height * 1280 / edge);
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
    check(frame->WritePixels(height, width * 3, UINT(pixels.size()), pixels.data()));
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
    number(count);
    write(bytes.data(), count);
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

static void still(IWICImagingFactory* factory, IStream* stream) {
    ComPtr<IWICBitmapDecoder> decoder;
    check(factory->CreateDecoderFromStream(stream, nullptr, WICDecodeMetadataCacheOnDemand, &decoder));
    ComPtr<IWICBitmapFrameDecode> frame;
    check(decoder->GetFrame(0, &frame));
    jpeg(factory, frame.Get(), photo_orientation(decoder.Get(), frame.Get()));
}

static ComPtr<IMFSample> sample_at(IMFSourceReader* reader, LONGLONG tick, ULONGLONG until) {
    stage = "seek";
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
    }, [&] { return GetTickCount64() >= until; });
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

static void video_frame(IWICImagingFactory* factory, IMFSample* sample, UINT32 width, UINT32 height, LONG stride,
                        const MFVideoArea& area, UINT orientation) {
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
    jpeg(factory, bitmap.Get(), orientation);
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

static void video_frames(IWICImagingFactory* factory, IStream* stream, ULONGLONG started) {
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
    number(DWORD((ticks + 9'999'999) / 10'000'000));
    unsigned taken = 0;
    for (const unsigned position : {10, 50, 85}) {
        // What one picture leaves of its share is there for the next.
        auto sample = sample_at(reader.Get(), LONGLONG(ticks * position / 100), started + ReadTime * ++taken / 3);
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
        video_frame(factory, sample.Get(), width, height, stride, area,
                    video_orientation(reader.Get(), UINT32(area.Area.cx), UINT32(area.Area.cy)));
    }
}

int wmain(int argc, wchar_t** argv) {
    const ULONGLONG started = GetTickCount64();
    if (argc != 2) return 1;
    if (FAILED(CoInitializeEx(nullptr, COINIT_MULTITHREADED))) return 1;
    int result = 1;
    try {
        ComPtr<IWICImagingFactory> factory;
        check(CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER,
            IID_PPV_ARGS(factory.GetAddressOf())));
        auto stream = input();
        if (!wcscmp(argv[1], L"still")) {
            still(factory.Get(), stream.Get());
        } else if (!wcscmp(argv[1], L"video")) {
            check(MFStartup(MF_VERSION, MFSTARTUP_NOSOCKET));
            try {
                video_frames(factory.Get(), stream.Get(), started);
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

#pragma once
#include <openjpeg.h>
#include <memory>

// OpenJPEG reads only the same bounded in-memory stream as WIC.
static OPJ_SIZE_T jp2Read(void* buffer, OPJ_SIZE_T count, void* source) {
    ULONG read = 0;
    if (count > MaxInput || FAILED(static_cast<IStream*>(source)->Read(buffer, ULONG(count), &read)) || !read)
        return OPJ_SIZE_T(-1);
    return read;
}

static OPJ_BOOL jp2Seek(OPJ_OFF_T offset, void* source) {
    LARGE_INTEGER move{};
    move.QuadPart = offset;
    return offset >= 0 && offset <= MaxInput &&
        SUCCEEDED(static_cast<IStream*>(source)->Seek(move, STREAM_SEEK_SET, nullptr));
}

static OPJ_OFF_T jp2Skip(OPJ_OFF_T offset, void* source) {
    LARGE_INTEGER move{};
    move.QuadPart = offset;
    return offset >= 0 && offset <= MaxInput &&
        SUCCEEDED(static_cast<IStream*>(source)->Seek(move, STREAM_SEEK_CUR, nullptr)) ? offset : -1;
}

static ComPtr<IWICBitmap> jp2Bitmap(IWICImagingFactory* factory, IStream* source) {
    STATSTG info{};
    check(source->Stat(&info, STATFLAG_NONAME));
    require(jp2Seek(0, source));
    std::unique_ptr<opj_stream_t, decltype(&opj_stream_destroy)> stream(
        opj_stream_default_create(OPJ_TRUE), opj_stream_destroy);
    std::unique_ptr<opj_codec_t, decltype(&opj_destroy_codec)> codec(
        opj_create_decompress(OPJ_CODEC_JP2), opj_destroy_codec);
    require(stream && codec);
    opj_stream_set_user_data(stream.get(), source, nullptr);
    opj_stream_set_user_data_length(stream.get(), info.cbSize.QuadPart);
    opj_stream_set_read_function(stream.get(), jp2Read);
    opj_stream_set_seek_function(stream.get(), jp2Seek);
    opj_stream_set_skip_function(stream.get(), jp2Skip);
    opj_dparameters_t params{};
    opj_set_default_decoder_parameters(&params);
    require(opj_setup_decoder(codec.get(), &params));
    opj_image_t* raw = nullptr;
    const auto ok = opj_read_header(stream.get(), codec.get(), &raw);
    std::unique_ptr<opj_image_t, decltype(&opj_image_destroy)> image(raw, opj_image_destroy);
    require(ok && image);

    // OpenJPEG expands each channel to 32 bits. Bound allocations before decoding tiles.
    const UINT w = image->x1, h = image->y1;
    require(!image->x0 && !image->y0 && w && h && w <= 30000 && h <= 30000 &&
            uint64_t(w) * h <= 24'000'000 && image->numcomps >= 1 && image->numcomps <= 4);
    require(opj_decode(codec.get(), stream.get(), image.get()) && opj_end_decompress(codec.get(), stream.get()));
    codec.reset();
    stream.reset();
    // Palette expansion and channel ordering can change the layout during decode.
    const auto n = image->numcomps;
    const bool gray = image->color_space == OPJ_CLRSPC_GRAY;
    const UINT colors = gray ? 1 : 3;
    require((gray || image->color_space == OPJ_CLRSPC_SRGB) && (n == colors || n == colors + 1));
    for (UINT i = 0; i < n; ++i) {
        const auto& c = image->comps[i];
        require(c.data && c.w == w && c.h == h && c.dx == 1 && c.dy == 1 &&
                !c.sgnd && c.prec && c.prec <= 16 && c.alpha == (i == colors ? 1 : 0));
    }
    std::vector<BYTE> pixels(size_t(w) * h * 4);
    for (size_t p = 0; p < size_t(w) * h; ++p) {
        const auto channel = [&](UINT i) {
            const auto& c = image->comps[i];
            const int maxValue = (1 << c.prec) - 1;
            return BYTE((std::clamp(int(c.data[p]), 0, maxValue) * 255 + maxValue / 2) / maxValue);
        };
        pixels[4*p] = channel(gray ? 0 : 2);
        pixels[4*p+1] = channel(gray ? 0 : 1);
        pixels[4*p+2] = channel(0);
        pixels[4*p+3] = n > colors ? channel(colors) : 255;
    }
    image.reset();
    ComPtr<IWICBitmap> bitmap;
    check(factory->CreateBitmapFromMemory(w, h, GUID_WICPixelFormat32bppBGRA,
        w * 4, UINT(pixels.size()), pixels.data(), &bitmap));
    return bitmap;
}

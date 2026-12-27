// Windows.Data.Pdf reads only the one staged input. No file picker, broker or network capability.
#define NOMINMAX
#include <windows.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Storage.Streams.h>
#include <winrt/Windows.Data.Pdf.h>
#include <winrt/Windows.Graphics.Imaging.h>
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <vector>

using namespace winrt::Windows::Storage::Streams;
using namespace winrt::Windows::Data::Pdf;
using winrt::Windows::Graphics::Imaging::BitmapEncoder;

static void emit(const void* data, DWORD count) {
    DWORD sent = 0;
    if (!WriteFile(GetStdHandle(STD_OUTPUT_HANDLE),data,count,&sent,nullptr) || sent != count) throw 1;
}

int wmain(int argc, wchar_t** argv) {
    try {
        if (argc != 2) return 1;
        const unsigned page = wcstoul(argv[1],nullptr,10);
        winrt::init_apartment(winrt::apartment_type::multi_threaded);
        InMemoryRandomAccessStream input;
        DataWriter writer(input);
        FILE* file = nullptr;
        if (_wfopen_s(&file,L"input",L"rb")) return 1;
        std::vector<uint8_t> buffer(65536);
        unsigned total = 0;
        while (size_t n = fread(buffer.data(),1,buffer.size(),file)) {
            total += unsigned(n);
            if (total > 256u*1024*1024) return 1;
            writer.WriteBytes(winrt::array_view<const uint8_t>(buffer.data(),buffer.data()+n));
            if (writer.StoreAsync().get() != n) return 1;
        }
        if (ferror(file)) return 1;
        fclose(file);
        writer.DetachStream();
        input.Seek(0);
        auto document = PdfDocument::LoadFromStreamAsync(input).get();
        const unsigned count = document.PageCount();
        if (!count || count > 9999 || page > count) return 1;
        const uint8_t header[] = {0,0,uint8_t(count >> 8),uint8_t(count)};
        emit(header,4);
        if (!page) return 0;
        auto selected = document.GetPage(page-1);
        const auto size = selected.Size();
        if (!(size.Width > 0 && size.Height > 0 && size.Width <= 30000 && size.Height <= 30000)) return 1;
        const double scale = 2048.0/std::max(size.Width,size.Height);
        PdfPageRenderOptions options;
        options.DestinationWidth(std::max(1u,unsigned(std::round(size.Width*scale))));
        options.DestinationHeight(std::max(1u,unsigned(std::round(size.Height*scale))));
        options.BitmapEncoderId(BitmapEncoder::JpegEncoderId());
        InMemoryRandomAccessStream output;
        selected.RenderToStreamAsync(output,options).get();
        selected.Close();
        if (!output.Size() || output.Size() > 16u*1024*1024) return 1;
        buffer.resize(size_t(output.Size()));
        DataReader reader(output.GetInputStreamAt(0));
        if (reader.LoadAsync(uint32_t(buffer.size())).get() != buffer.size()) return 1;
        reader.ReadBytes(buffer);
        emit(buffer.data(),DWORD(buffer.size()));
        return 0;
    } catch (...) { return 1; }
}

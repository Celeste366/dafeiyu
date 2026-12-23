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
#include <vector>

using Microsoft::WRL::ComPtr;
constexpr DWORD MaxInput = 24 * 1024 * 1024;
constexpr DWORD MaxJpeg = 1024 * 1024;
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

static void jpeg(IWICImagingFactory* factory, IWICBitmapSource* source) {
    UINT width, height;
    check(source->GetSize(&width, &height));
    require(width && height && width <= 20000 && height <= 20000 && uint64_t(width) * height <= 48'000'000);
    UINT edge = (std::max)(width, height);
    ComPtr<IWICBitmapScaler> scaler;
    if (edge > 1280) {
        check(factory->CreateBitmapScaler(&scaler));
        check(scaler->Initialize(source, (std::max)(1u, width * 1280 / edge),
            (std::max)(1u, height * 1280 / edge), WICBitmapInterpolationModeFant));
        source = scaler.Get();
    }
    ComPtr<IWICFormatConverter> bgr;
    check(factory->CreateFormatConverter(&bgr));
    check(bgr->Initialize(source, GUID_WICPixelFormat24bppBGR, WICBitmapDitherTypeNone,
        nullptr, 0, WICBitmapPaletteTypeCustom));

    ComPtr<IStream> output;
    check(CreateStreamOnHGlobal(nullptr, TRUE, &output));
    ComPtr<IWICBitmapEncoder> encoder;
    check(factory->CreateEncoder(GUID_ContainerFormatJpeg, nullptr, &encoder));
    check(encoder->Initialize(output.Get(), WICBitmapEncoderNoCache));
    ComPtr<IWICBitmapFrameEncode> frame;
    ComPtr<IPropertyBag2> properties;
    check(encoder->CreateNewFrame(&frame, &properties));
    check(frame->Initialize(properties.Get()));
    check(bgr->GetSize(&width, &height));
    check(frame->SetSize(width, height));
    WICPixelFormatGUID target = GUID_WICPixelFormat24bppBGR;
    check(frame->SetPixelFormat(&target));
    require(target == GUID_WICPixelFormat24bppBGR);
    check(frame->WriteSource(bgr.Get(), nullptr));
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

static void still(IWICImagingFactory* factory, IStream* stream) {
    ComPtr<IWICBitmapDecoder> decoder;
    check(factory->CreateDecoderFromStream(stream, nullptr, WICDecodeMetadataCacheOnDemand, &decoder));
    ComPtr<IWICBitmapFrameDecode> frame;
    check(decoder->GetFrame(0, &frame));
    jpeg(factory, frame.Get());
}

static ComPtr<IMFSample> sample_at(IMFSourceReader* reader, LONGLONG tick) {
    stage = "seek";
    PROPVARIANT time{};
    time.vt = VT_I8;
    time.hVal.QuadPart = tick;
    check(reader->SetCurrentPosition(GUID_NULL, time));
    ComPtr<IMFSample> nearest;
    DWORD flags = 0;
    stage = "read sample";
    for (unsigned attempt = 0; attempt < 60; ++attempt) {
        LONGLONG timestamp;
        ComPtr<IMFSample> sample;
        check(reader->ReadSample(FirstVideo, 0, nullptr, &flags, &timestamp, &sample));
        if (flags & MF_SOURCE_READERF_ERROR) throw E_FAIL;
        // A seek can first deliver a media-type change and samples before the
        // requested timestamp. Keep reading up to the requested frame.
        if (sample) {
            nearest = sample;
            if (timestamp >= tick) return sample;
        }
        if (flags & MF_SOURCE_READERF_ENDOFSTREAM) break;
    }
    if (!nearest) std::fprintf(stderr, "source reader flags=0x%08lX\n", flags);
    require(nearest.Get() != nullptr);
    return nearest;
}

static void video_frame(IWICImagingFactory* factory, IMFSample* sample, UINT32 width, UINT32 height, LONG stride) {
    stage = "read bitmap layout";
    ComPtr<IMFMediaBuffer> buffer;
    check(sample->ConvertToContiguousBuffer(&buffer));
    DWORD pitch = DWORD(stride < 0 ? -int64_t(stride) : stride);
    require(pitch >= width * 4 && pitch <= 16384);
    std::vector<BYTE> pixels(size_t(width) * height * 4);
    BYTE* bytes;
    DWORD count;
    check(buffer->Lock(&bytes, nullptr, &count));
    if (uint64_t(pitch) * (height - 1) + width * 4 <= count) {
        for (UINT32 y = 0; y < height; ++y) {
            const UINT32 source = stride < 0 ? height - 1 - y : y;
            CopyMemory(pixels.data() + y * width * 4, bytes + size_t(source) * pitch, width * 4);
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
    check(factory->CreateBitmapFromMemory(width, height, GUID_WICPixelFormat32bppBGR, width * 4,
        DWORD(pixels.size()), pixels.data(), &bitmap));
    jpeg(factory, bitmap.Get());
}

static void video_frames(IWICImagingFactory* factory, IStream* stream) {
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
    for (const unsigned position : {10, 50, 85}) {
        auto sample = sample_at(reader.Get(), LONGLONG(ticks * position / 100));
        stage = "read frame format";
        type.Reset();
        check(reader->GetCurrentMediaType(FirstVideo, &type));
        GUID format;
        check(type->GetGUID(MF_MT_SUBTYPE, &format));
        require(format == MFVideoFormat_RGB32);
        UINT32 width, height, pitch;
        check(MFGetAttributeSize(type.Get(), MF_MT_FRAME_SIZE, &width, &height));
        require(width && height && width <= 4096 && height <= 4096 && uint64_t(width) * height <= 4'200'000);
        LONG stride;
        if (SUCCEEDED(type->GetUINT32(MF_MT_DEFAULT_STRIDE, &pitch))) {
            stride = LONG(pitch);
        } else {
            check(MFGetStrideForBitmapInfoHeader(MFVideoFormat_RGB32.Data1, width, &stride));
        }
        video_frame(factory, sample.Get(), width, height, stride);
    }
}

int wmain(int argc, wchar_t** argv) {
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
                video_frames(factory.Get(), stream.Get());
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

using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace ImgToJpg
{
    /// <summary>HEIC decoding through the libheif DLLs in the "heif" folder, so Windows needs no HEVC extension.</summary>
    static class Heif
    {
        const string Dll = "libheif.dll";
        static readonly bool available = Load();
        public static bool Available { get { return available; } }

        static bool Load()
        {
            try
            {
                string p = Path.Combine(Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location), "heif", Dll);
                // 8 = resolve its dependencies from its own folder; DllImport then finds the loaded module by name
                return File.Exists(p) && LoadLibraryEx(p, IntPtr.Zero, 8) != IntPtr.Zero;
            }
            catch (Exception) { return false; }
        }

        public static bool IsHeic(Stream s)
        {
            var b = new byte[12];
            int n = s.Read(b, 0, 12);
            s.Position = 0;
            if (n < 12 || Encoding.ASCII.GetString(b, 4, 4) != "ftyp") return false;
            string brand = Encoding.ASCII.GetString(b, 8, 4);
            return brand.StartsWith("hei") || brand.StartsWith("hev") || brand == "mif1" || brand == "msf1";
        }

        public sealed class Picture : IDisposable
        {
            GCHandle pin;
            IntPtr ctx, handle;
            public int Width, Height;
            public byte[] Exif;     // starts at the TIFF header
            public byte[] Icc;

            public Picture(byte[] file, int threads)
            {
                pin = GCHandle.Alloc(file, GCHandleType.Pinned);
                try
                {
                    ctx = heif_context_alloc();
                    heif_context_set_max_decoding_threads(ctx, threads);
                    Check(heif_context_read_from_memory_without_copy(ctx, pin.AddrOfPinnedObject(), (UIntPtr)file.Length, IntPtr.Zero));
                    Check(heif_context_get_primary_image_handle(ctx, out handle));
                    Width = heif_image_handle_get_width(handle);
                    Height = heif_image_handle_get_height(handle);
                    ReadExif();
                    int n = (int)heif_image_handle_get_raw_color_profile_size(handle);
                    if (n > 0)
                    {
                        var icc = new byte[n];
                        if (heif_image_handle_get_raw_color_profile(handle, icc).Code == 0) Icc = icc;
                    }
                }
                catch { Dispose(); throw; }
            }

            void ReadExif()
            {
                var ids = new uint[1];
                if (heif_image_handle_get_list_of_metadata_block_IDs(handle, "Exif", ids, 1) < 1) return;
                int n = (int)heif_image_handle_get_metadata_size(handle, ids[0]);
                if (n < 12) return;
                var raw = new byte[n];
                if (heif_image_handle_get_metadata(handle, ids[0], raw).Code != 0) return;
                long start = 4 + (((long)raw[0] << 24) | ((long)raw[1] << 16) | ((long)raw[2] << 8) | raw[3]);
                if (start + 8 > n) return;
                Exif = new byte[n - start];
                Array.Copy(raw, start, Exif, 0, Exif.Length);
                ResetOrientation(Exif);
            }

            /// <summary>Upright pixels: libheif applies the rotation stored in the file.</summary>
            public unsafe BitmapSource Decode(out bool alpha)
            {
                alpha = heif_image_handle_has_alpha_channel(handle) != 0;
                IntPtr img;
                Check(heif_decode_image(handle, out img, 1, alpha ? 11 : 10, IntPtr.Zero));
                try
                {
                    int stride, w = heif_image_get_width(img, 10), h = heif_image_get_height(img, 10);
                    IntPtr plane = heif_image_get_plane(img, 10, out stride);
                    if (plane == IntPtr.Zero) throw new FileFormatException();
                    if (alpha)
                        for (int y = 0; y < h; y++)
                        {
                            byte* p = (byte*)plane + (long)y * stride;
                            for (int x = 0; x < w; x++, p += 4) { byte t = p[0]; p[0] = p[2]; p[2] = t; }
                        }
                    var b = BitmapSource.Create(w, h, 96, 96, alpha ? PixelFormats.Bgra32 : PixelFormats.Rgb24, null, plane, stride * h, stride);
                    b.Freeze();
                    return b;
                }
                finally { heif_image_release(img); }
            }

            public void Dispose()
            {
                if (handle != IntPtr.Zero) { heif_image_handle_release(handle); handle = IntPtr.Zero; }
                if (ctx != IntPtr.Zero) { heif_context_free(ctx); ctx = IntPtr.Zero; }
                if (pin.IsAllocated) pin.Free();
            }
        }

        static void ResetOrientation(byte[] t)
        {
            bool le = t[0] == 'I';
            Func<int, int> u16 = o => le ? t[o] | t[o + 1] << 8 : t[o] << 8 | t[o + 1];
            long ifd = le ? (uint)(u16(4) | u16(6) << 16) : (uint)(u16(4) << 16 | u16(6));
            if (ifd + 2 > t.Length) return;
            int count = u16((int)ifd);
            for (int i = 0; i < count; i++)
            {
                long e = ifd + 2 + 12L * i;
                if (e + 12 > t.Length) return;
                if (u16((int)e) != 274) continue;
                t[e + 8] = (byte)(le ? 1 : 0);
                t[e + 9] = (byte)(le ? 0 : 1);
                return;
            }
        }

        /// <summary>Inserts the original EXIF and colour profile after the JFIF header of an encoded JPG.</summary>
        public static MemoryStream AddSegments(MemoryStream jpg, byte[] exif, byte[] icc)
        {
            var src = jpg.GetBuffer();
            int len = (int)jpg.Length, at = 2;
            if (src[2] == 0xFF && src[3] == 0xE0) at = 4 + (src[4] << 8 | src[5]);
            var o = new MemoryStream(len + 4096 + (icc == null ? 0 : icc.Length));
            o.Write(src, 0, at);
            if (exif != null && exif.Length <= 65527) Segment(o, 0xE1, Encoding.ASCII.GetBytes("Exif\0\0"), exif, 0, exif.Length);
            if (icc != null)
            {
                const int Max = 65519;
                int parts = (icc.Length + Max - 1) / Max;
                for (int i = 0; parts <= 255 && i < parts; i++)
                {
                    var head = new List<byte>(Encoding.ASCII.GetBytes("ICC_PROFILE\0"));
                    head.Add((byte)(i + 1));
                    head.Add((byte)parts);
                    Segment(o, 0xE2, head.ToArray(), icc, i * Max, Math.Min(Max, icc.Length - i * Max));
                }
            }
            o.Write(src, at, len - at);
            return o;
        }

        static void Segment(Stream o, byte marker, byte[] head, byte[] data, int from, int count)
        {
            int n = 2 + head.Length + count;
            o.WriteByte(0xFF); o.WriteByte(marker); o.WriteByte((byte)(n >> 8)); o.WriteByte((byte)n);
            o.Write(head, 0, head.Length);
            o.Write(data, from, count);
        }

        static void Check(Error e)
        {
            if (e.Code != 0) throw new FileFormatException(Marshal.PtrToStringAnsi(e.Message) ?? "libheif");
        }

        [StructLayout(LayoutKind.Sequential)]
        struct Error { public int Code, Sub; public IntPtr Message; }

        const CallingConvention C = CallingConvention.Cdecl;
        [DllImport("kernel32", CharSet = CharSet.Unicode)] static extern IntPtr LoadLibraryEx(string p, IntPtr r, uint flags);
        [DllImport(Dll, CallingConvention = C)] static extern IntPtr heif_context_alloc();
        [DllImport(Dll, CallingConvention = C)] static extern void heif_context_free(IntPtr c);
        [DllImport(Dll, CallingConvention = C)] static extern void heif_context_set_max_decoding_threads(IntPtr c, int n);
        [DllImport(Dll, CallingConvention = C)] static extern Error heif_context_read_from_memory_without_copy(IntPtr c, IntPtr mem, UIntPtr size, IntPtr o);
        [DllImport(Dll, CallingConvention = C)] static extern Error heif_context_get_primary_image_handle(IntPtr c, out IntPtr h);
        [DllImport(Dll, CallingConvention = C)] static extern void heif_image_handle_release(IntPtr h);
        [DllImport(Dll, CallingConvention = C)] static extern int heif_image_handle_get_width(IntPtr h);
        [DllImport(Dll, CallingConvention = C)] static extern int heif_image_handle_get_height(IntPtr h);
        [DllImport(Dll, CallingConvention = C)] static extern int heif_image_handle_has_alpha_channel(IntPtr h);
        [DllImport(Dll, CallingConvention = C, CharSet = CharSet.Ansi)] static extern int heif_image_handle_get_list_of_metadata_block_IDs(IntPtr h, string type, [Out] uint[] ids, int count);
        [DllImport(Dll, CallingConvention = C)] static extern UIntPtr heif_image_handle_get_metadata_size(IntPtr h, uint id);
        [DllImport(Dll, CallingConvention = C)] static extern Error heif_image_handle_get_metadata(IntPtr h, uint id, [Out] byte[] data);
        [DllImport(Dll, CallingConvention = C)] static extern UIntPtr heif_image_handle_get_raw_color_profile_size(IntPtr h);
        [DllImport(Dll, CallingConvention = C)] static extern Error heif_image_handle_get_raw_color_profile(IntPtr h, [Out] byte[] data);
        [DllImport(Dll, CallingConvention = C)] static extern Error heif_decode_image(IntPtr h, out IntPtr img, int colorspace, int chroma, IntPtr options);
        [DllImport(Dll, CallingConvention = C)] static extern void heif_image_release(IntPtr img);
        [DllImport(Dll, CallingConvention = C)] static extern int heif_image_get_width(IntPtr img, int channel);
        [DllImport(Dll, CallingConvention = C)] static extern int heif_image_get_height(IntPtr img, int channel);
        [DllImport(Dll, CallingConvention = C)] static extern IntPtr heif_image_get_plane(IntPtr img, int channel, out int stride);
    }
}

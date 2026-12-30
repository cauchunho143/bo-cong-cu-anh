using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

namespace ImgToJpg
{
    public enum SaveMode { Auto, Beside, Custom }

    public enum JobState { Waiting, Running, Done, Skipped, Failed }

    public class Job : INotifyPropertyChanged
    {
        public string Source { get; private set; }
        public string SubDir { get; private set; }   // folder structure to recreate under the output folder
        public long Size { get; private set; }
        public long OutSize;
        public string Target;

        public string Root { get; private set; }     // the folder the picture was added from

        public Job(string source, string subDir, string root)
        {
            Source = source;
            Root = root;
            SubDir = subDir ?? "";
            try { Size = new FileInfo(source).Length; } catch { }
        }

        /// <summary>"F:\Photos\Trip" gives "F:\Photos\Trip _JPG"; a drive root gives "F:\_JPG".</summary>
        public string AutoDir
        {
            get
            {
                string r = Root.TrimEnd('\\');
                return Path.GetDirectoryName(Root) == null ? r + "\\_JPG" : r + " _JPG";
            }
        }

        /// <summary>AutoDir plus the picture's own subfolder below Root.</summary>
        public string AutoTargetDir
        {
            get { return Path.Combine(AutoDir, Path.GetDirectoryName(Source).Substring(Root.TrimEnd('\\').Length).Trim('\\')); }
        }

        public string Name { get { return Path.GetFileName(Source); } }
        public string SizeText { get { return Engine.FormatSize(Size); } }

        JobState state;
        string message = "Chờ";
        public JobState State { get { return state; } }
        public string Message { get { return message; } }

        public void Set(JobState s, string msg)
        {
            state = s;
            message = msg;
            var h = PropertyChanged;
            if (h != null)
            {
                h(this, new PropertyChangedEventArgs("State"));
                h(this, new PropertyChangedEventArgs("Message"));
            }
        }

        public event PropertyChangedEventHandler PropertyChanged;
    }

    /// <summary>Converts a list of jobs to JPG on dedicated threads spread over every CPU socket.</summary>
    public class Engine
    {
        public static readonly HashSet<string> Extensions = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            ".png", ".webp", ".heic", ".heif", ".hif", ".avif", ".bmp", ".dib", ".gif", ".tif", ".tiff", ".ico",
            ".jpg", ".jpeg", ".jpe", ".jfif", ".wdp", ".jxr", ".hdp", ".dds",
            ".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf"
        };

        readonly IList<Job> jobs;
        readonly SaveMode mode;
        readonly string outDir;      // SaveMode.Custom only
        readonly int quality;
        readonly bool overwrite;
        readonly int threadCount;

        readonly HashSet<string> reserved = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        readonly object memLock = new object();
        long memBudget, memUsed;
        int next = -1, finished, alive;
        volatile bool cancel;

        public int Finished { get { return finished; } }
        public int Total { get { return jobs.Count; } }
        public bool Cancelled { get { return cancel; } }

        /// <summary>Raised once, on a worker thread, after the last job.</summary>
        public event Action Completed;

        public Engine(IList<Job> jobs, SaveMode mode, string outDir, int quality, bool overwrite, int threads)
        {
            this.jobs = jobs;
            this.mode = mode;
            this.outDir = mode == SaveMode.Custom ? Path.GetFullPath(outDir) : null;
            this.quality = Math.Max(1, Math.Min(100, quality));
            this.overwrite = overwrite;
            threadCount = Math.Max(1, Math.Min(threads <= 0 ? CpuThreads : threads, Math.Max(1, jobs.Count)));
        }

        public void Cancel() { cancel = true; }

        public void Start()
        {
            var starter = new Thread(Prepare);
            starter.IsBackground = true;
            starter.Start();
        }

        void Prepare()
        {
            memBudget = Math.Max(512L << 20, (long)(AvailableMemory() * 0.6));

            // Names are assigned up front, in list order, so a.png + a.webp always give a.jpg + a (1).jpg.
            foreach (var j in jobs) reserved.Add(j.Source);
            foreach (var j in jobs)
            {
                string want = WantedPath(j, "");
                j.Target = Same(want, j.Source) ? null : Reserve(want);
            }

            alive = threadCount;
            for (int i = 0; i < threadCount; i++)
            {
                int index = i;
                var t = new Thread(delegate() { Work(index); });
                t.IsBackground = true;
                t.Priority = ThreadPriority.BelowNormal;   // keep the PC usable at 100% CPU
                t.Start();
            }
        }

        void Work(int index)
        {
            try
            {
                SpreadOverSockets(index);
                while (!cancel)
                {
                    int i = Interlocked.Increment(ref next);
                    if (i >= jobs.Count) break;
                    var job = jobs[i];
                    job.Set(JobState.Running, "Đang xử lý");
                    try { Convert(job); }
                    catch (Exception ex) { job.Set(JobState.Failed, Describe(ex, job.Source)); }
                    Interlocked.Increment(ref finished);
                }
            }
            finally
            {
                var d = Dispatcher.FromThread(Thread.CurrentThread);
                if (d != null) d.InvokeShutdown();
                if (Interlocked.Decrement(ref alive) == 0)
                {
                    var h = Completed;
                    if (h != null) h();
                }
            }
        }

        // ---------------------------------------------------------------- conversion

        void Convert(Job job)
        {
            job.OutSize = 0;
            using (var input = OpenInput(job.Source))
            {
                if (IsJpeg(input))
                {
                    // Already JPEG data: copy the bytes, re-encoding would only lose quality.
                    if (job.Target == null) { job.Set(JobState.Skipped, "Đã là JPG"); return; }
                    WriteFile(job.Target, input, job.Source);
                    job.OutSize = input.Length;
                    job.Set(JobState.Done, "Xong (giữ nguyên)");
                    return;
                }

                if (Heif.Available && Heif.IsHeic(input) && TryHeic(job, input)) return;

                var decoder = BitmapDecoder.Create(input,
                    BitmapCreateOptions.PreservePixelFormat, BitmapCacheOption.None);

                int pages = 1;
                BitmapFrame first = decoder.Frames[0];
                if (decoder is TiffBitmapDecoder) pages = decoder.Frames.Count;
                else if (decoder is IconBitmapDecoder)
                    foreach (var f in decoder.Frames)
                        if (f.PixelWidth > first.PixelWidth ||
                            (f.PixelWidth == first.PixelWidth && f.Format.BitsPerPixel > first.Format.BitsPerPixel)) first = f;

                for (int p = 0; p < pages; p++)
                {
                    if (p > 0 && cancel) { job.Set(JobState.Failed, "Đã dừng giữa chừng"); return; }
                    string target = p == 0
                        ? (job.Target ?? Reserve(WantedPath(job, "")))
                        : Reserve(WantedPath(job, "_trang" + (p + 1)));
                    if (p == 0) job.Target = target;
                    job.OutSize += ConvertFrame(p == 0 ? first : decoder.Frames[p], target, job.Source);
                }
                job.Set(JobState.Done, pages > 1 ? "Xong (" + pages + " trang)" : "Xong");
            }
        }

        /// <summary>False when libheif cannot read the file, so the Windows codec gets a try.</summary>
        bool TryHeic(Job job, Stream input)
        {
            var bytes = new byte[input.Length];
            for (int n, at = 0; at < bytes.Length && (n = input.Read(bytes, at, bytes.Length - at)) > 0; at += n) { }
            input.Position = 0;
            try
            {
                using (var pic = new Heif.Picture(bytes, Math.Max(1, Math.Min(8, CpuThreads / threadCount))))
                {
                    if (pic.Width > 65535 || pic.Height > 65535)
                        throw new UserError("Ảnh quá lớn: JPG tối đa 65535 px mỗi cạnh");
                    long need = (long)pic.Width * pic.Height * 12;
                    AcquireMemory(need);
                    try
                    {
                        bool alpha;
                        BitmapSource img = pic.Decode(out alpha);
                        if (alpha) img = FlattenOnWhite(img);
                        using (var ms = new MemoryStream())
                        {
                            Encode(img, null, null, ms);
                            using (var full = Heif.AddSegments(ms, pic.Exif, pic.Icc))
                            {
                                if (job.Target == null) job.Target = Reserve(WantedPath(job, ""));
                                WriteFile(job.Target, full, job.Source);
                                job.OutSize = full.Length;
                            }
                        }
                    }
                    finally { ReleaseMemory(need); }
                }
            }
            catch (FileFormatException) { return false; }
            job.Set(JobState.Done, "Xong");
            return true;
        }

        long ConvertFrame(BitmapFrame frame, string target, string source)
        {
            int w = frame.PixelWidth, h = frame.PixelHeight;
            if (w > 65535 || h > 65535)
                throw new UserError("Ảnh quá lớn: JPG tối đa 65535 px mỗi cạnh");

            long need = (long)w * h * 12;
            AcquireMemory(need);
            try
            {
                var meta = SafeMetadata(frame);
                int orientation = ReadOrientation(meta, source);
                var contexts = SafeContexts(frame);

                BitmapSource img;
                if (HasAlpha(frame)) img = FlattenOnWhite(frame);
                else if (frame.Format == PixelFormats.Gray8 || frame.Format == PixelFormats.Bgr24) img = frame;
                else if (IsGray(frame.Format)) img = new FormatConvertedBitmap(frame, PixelFormats.Gray8, null, 0);
                else if (frame.Format == PixelFormats.Cmyk32)
                {
                    img = CmykToRgb(frame, contexts);
                    contexts = null;    // a CMYK profile must not be attached to RGB pixels
                }
                else img = new FormatConvertedBitmap(frame, PixelFormats.Bgr24, null, 0);

                img = Orient(img, orientation);

                using (var ms = new MemoryStream())
                {
                    var exif = BuildExif(meta);
                    try { Encode(img, exif, contexts, ms); }
                    catch (Exception)
                    {
                        if (exif == null && contexts == null) throw;
                        ms.SetLength(0);        // odd metadata or profile: the picture still matters more
                        Encode(img, null, null, ms);
                    }
                    WriteFile(target, ms, source);
                    return ms.Length;
                }
            }
            finally { ReleaseMemory(need); }
        }

        void Encode(BitmapSource img, BitmapMetadata meta, System.Collections.ObjectModel.ReadOnlyCollection<ColorContext> contexts, Stream s)
        {
            var enc = new JpegBitmapEncoder();
            enc.QualityLevel = quality;
            enc.Frames.Add(BitmapFrame.Create(img, null, meta, contexts));
            enc.Save(s);
        }

        static bool HasAlpha(BitmapSource b)
        {
            var f = b.Format;
            if (f == PixelFormats.Bgra32 || f == PixelFormats.Pbgra32 || f == PixelFormats.Rgba64 ||
                f == PixelFormats.Prgba64 || f == PixelFormats.Rgba128Float || f == PixelFormats.Prgba128Float) return true;
            if (b.Palette != null)
                foreach (var c in b.Palette.Colors) if (c.A < 255) return true;
            return false;
        }

        static bool IsGray(PixelFormat f)
        {
            return f == PixelFormats.BlackWhite || f == PixelFormats.Gray2 || f == PixelFormats.Gray4 ||
                   f == PixelFormats.Gray16 || f == PixelFormats.Gray32Float;
        }

        static BitmapSource FlattenOnWhite(BitmapSource src)
        {
            int w = src.PixelWidth, h = src.PixelHeight, stride = w * 4;
            BitmapSource p = src.Format == PixelFormats.Pbgra32
                ? src : new FormatConvertedBitmap(src, PixelFormats.Pbgra32, null, 0);
            var dst = new WriteableBitmap(w, h, 96, 96, PixelFormats.Bgr32, null);
            // One pass over the source: a lazily decoded PNG would restart from the top for every strip.
            dst.Lock();
            try
            {
                p.CopyPixels(new System.Windows.Int32Rect(0, 0, w, h), dst.BackBuffer, dst.BackBufferStride * h, dst.BackBufferStride);
                unsafe
                {
                    byte* row = (byte*)dst.BackBuffer;
                    for (int y = 0; y < h; y++, row += dst.BackBufferStride)
                        for (byte* q = row, end = row + stride; q < end; q += 4)
                        {
                            int inv = 255 - q[3];       // premultiplied colour + white * (1 - alpha)
                            if (inv == 0) continue;
                            q[0] = (byte)Math.Min(255, q[0] + inv);
                            q[1] = (byte)Math.Min(255, q[1] + inv);
                            q[2] = (byte)Math.Min(255, q[2] + inv);
                            q[3] = 255;
                        }
                }
            }
            finally { dst.Unlock(); }
            dst.Freeze();
            return dst;
        }

        static BitmapSource CmykToRgb(BitmapSource src, System.Collections.ObjectModel.ReadOnlyCollection<ColorContext> contexts)
        {
            if (contexts != null && contexts.Count > 0)
            {
                try
                {
                    return new CachedBitmap(new ColorConvertedBitmap(src, contexts[0],
                        new ColorContext(PixelFormats.Bgr24), PixelFormats.Bgr24),
                        BitmapCreateOptions.None, BitmapCacheOption.OnLoad);
                }
                catch (Exception) { }
            }
            return new FormatConvertedBitmap(src, PixelFormats.Bgr24, null, 0);
        }

        static BitmapSource Orient(BitmapSource img, int o)
        {
            if (o < 2 || o > 8) return img;
            var g = new TransformGroup();
            if (o == 2 || o == 5 || o == 7) g.Children.Add(new ScaleTransform(-1, 1));
            if (o == 4) g.Children.Add(new ScaleTransform(1, -1));
            int angle = o == 3 ? 180 : (o == 6 || o == 7) ? 90 : (o == 5 || o == 8) ? 270 : 0;
            if (angle != 0) g.Children.Add(new RotateTransform(angle));
            var cached = new CachedBitmap(img, BitmapCreateOptions.None, BitmapCacheOption.OnLoad);
            return new TransformedBitmap(cached, g);
        }

        // ---------------------------------------------------------------- metadata

        static BitmapMetadata SafeMetadata(BitmapFrame f)
        {
            try { return f.Metadata as BitmapMetadata; } catch (Exception) { return null; }
        }

        static System.Collections.ObjectModel.ReadOnlyCollection<ColorContext> SafeContexts(BitmapFrame f)
        {
            try { return f.ColorContexts; } catch (Exception) { return null; }
        }

        static object Query(BitmapMetadata m, string q)
        {
            try { return m.GetQuery(q); } catch (Exception) { return null; }
        }

        static int ReadOrientation(BitmapMetadata m, string source)
        {
            // HEIF/AVIF decoders already return upright pixels.
            string ext = Path.GetExtension(source).ToLowerInvariant();
            if (m == null || ext == ".heic" || ext == ".heif" || ext == ".avif") return 1;
            object v = Query(m, "System.Photo.Orientation");
            return v is ushort ? (ushort)v : 1;
        }

        static readonly int[] IfdTags = { 270, 271, 272, 306, 315, 33432 };

        static BitmapMetadata BuildExif(BitmapMetadata src)
        {
            if (src == null) return null;
            foreach (string root in new[] { "/ifd", "/app1/ifd" })
            {
                if (!(Query(src, root) is BitmapMetadata)) continue;
                var dst = new BitmapMetadata("jpg");
                int n = 0;
                foreach (int tag in IfdTags)
                {
                    string q = "/{ushort=" + tag + "}";
                    if (Copy(dst, "/app1/ifd" + q, Query(src, root + q))) n++;
                }
                foreach (string block in new[] { "/exif", "/gps" })
                {
                    var sub = Query(src, root + block) as BitmapMetadata;
                    if (sub == null) continue;
                    var names = new List<string>();
                    try { foreach (string q in sub) names.Add(q); } catch (Exception) { }
                    foreach (string q in names)
                    {
                        // maker note, stored pixel size and interop pointer are wrong once re-encoded
                        if (q.Contains("=37500}") || q.Contains("=40962}") || q.Contains("=40963}") || q.Contains("=40965}")) continue;
                        if (Copy(dst, "/app1/ifd" + block + q, Query(sub, q))) n++;
                    }
                }
                return n > 0 ? dst : null;
            }
            return null;
        }

        static bool Copy(BitmapMetadata dst, string q, object value)
        {
            if (value == null || value is BitmapMetadata) return false;
            try { dst.SetQuery(q, value); return true; } catch (Exception) { return false; }
        }

        // ---------------------------------------------------------------- files

        static Stream OpenInput(string path)
        {
            if (new FileInfo(path).Length < (256L << 20)) return new MemoryStream(File.ReadAllBytes(path), false);
            return new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20);
        }

        static bool IsJpeg(Stream s)
        {
            var b = new byte[3];
            int n = s.Read(b, 0, 3);
            s.Position = 0;
            return n == 3 && b[0] == 0xFF && b[1] == 0xD8 && b[2] == 0xFF;
        }

        void WriteFile(string target, Stream data, string source)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(target));
            string tmp = target + "." + Guid.NewGuid().ToString("N").Substring(0, 8) + ".tmp";
            try
            {
                using (var f = new FileStream(tmp, FileMode.CreateNew, FileAccess.Write, FileShare.None, 1 << 16))
                {
                    data.Position = 0;
                    data.CopyTo(f, 1 << 20);
                }
                try { File.SetLastWriteTime(tmp, File.GetLastWriteTime(source)); } catch (Exception) { }
                if (overwrite && File.Exists(target)) File.Delete(target);
                File.Move(tmp, target);
            }
            catch
            {
                try { File.Delete(tmp); } catch (Exception) { }
                throw;
            }
        }

        string WantedPath(Job j, string suffix)
        {
            string dir = mode == SaveMode.Custom ? Path.Combine(outDir, j.SubDir)
                : mode == SaveMode.Beside ? Path.GetDirectoryName(j.Source) : j.AutoTargetDir;
            return Path.Combine(dir, Path.GetFileNameWithoutExtension(j.Source) + suffix + ".jpg");
        }

        /// <summary>Picks a free name. Never a source file, never another result of this run.</summary>
        string Reserve(string want)
        {
            string dir = Path.GetDirectoryName(want), name = Path.GetFileNameWithoutExtension(want);
            lock (reserved)
            {
                string p = want;
                for (int i = 1; reserved.Contains(p) || (!overwrite && File.Exists(p)); i++)
                    p = Path.Combine(dir, name + " (" + i + ").jpg");
                reserved.Add(p);
                return p;
            }
        }

        static bool Same(string a, string b) { return string.Equals(a, b, StringComparison.OrdinalIgnoreCase); }

        class UserError : Exception { public UserError(string m) : base(m) { } }

        static string Describe(Exception ex, string path)
        {
            if (ex is UserError) return ex.Message;
            if (ex is OutOfMemoryException) return "Không đủ RAM cho ảnh này";
            if (ex is UnauthorizedAccessException) return "Không có quyền đọc/ghi file";
            if (ex is FileNotFoundException || ex is DirectoryNotFoundException) return "Không tìm thấy file";
            if (ex is IOException && !(ex is FileFormatException)) return "Lỗi đọc/ghi: " + ex.Message;
            string ext = Path.GetExtension(path).ToLowerInvariant();
            if (ext == ".heic" || ext == ".heif") return Heif.Available ? "File hỏng hoặc không hỗ trợ" : "Thiếu thư mục heif cạnh file .exe";
            if (ext == ".avif") return "File hỏng hoặc thiếu AV1 Video Extension";
            return "File hỏng hoặc không hỗ trợ";
        }

        public static string FormatSize(long b)
        {
            if (b >= 1L << 30) return (b / (double)(1L << 30)).ToString("0.0") + " GB";
            if (b >= 1L << 20) return (b / (double)(1L << 20)).ToString("0.0") + " MB";
            return Math.Max(b > 0 ? 1 : 0, b >> 10) + " KB";
        }

        // ---------------------------------------------------------------- memory and CPU

        void AcquireMemory(long need)
        {
            lock (memLock)
            {
                while (memUsed > 0 && memUsed + need > memBudget) Monitor.Wait(memLock);
                memUsed += need;
            }
        }

        void ReleaseMemory(long need)
        {
            lock (memLock) { memUsed -= need; Monitor.PulseAll(memLock); }
        }

        [StructLayout(LayoutKind.Sequential)]
        class MemStatus
        {
            public uint Length = 64, Load;
            public ulong TotalPhys, AvailPhys, TotalPage, AvailPage, TotalVirtual, AvailVirtual, Ext;
        }

        [StructLayout(LayoutKind.Sequential)]
        struct GroupAffinity
        {
            public UIntPtr Mask;
            public ushort Group, R0, R1, R2;
        }

        [DllImport("kernel32")] static extern bool GlobalMemoryStatusEx([In, Out] MemStatus s);
        [DllImport("kernel32")] static extern uint GetActiveProcessorCount(ushort group);
        [DllImport("kernel32")] static extern ushort GetActiveProcessorGroupCount();
        [DllImport("kernel32")] static extern IntPtr GetCurrentThread();
        [DllImport("kernel32")] static extern bool SetThreadGroupAffinity(IntPtr t, ref GroupAffinity a, IntPtr previous);

        static long AvailableMemory()
        {
            var m = new MemStatus();
            return GlobalMemoryStatusEx(m) ? (long)m.AvailPhys : 2L << 30;
        }

        /// <summary>Logical processors over all sockets (Environment.ProcessorCount sees one group only).</summary>
        public static int CpuThreads
        {
            get
            {
                try { return Math.Max(1, (int)GetActiveProcessorCount(0xFFFF)); }
                catch (Exception) { return Environment.ProcessorCount; }
            }
        }

        // Windows keeps a process inside one group of up to 64 logical CPUs unless its threads ask otherwise.
        static void SpreadOverSockets(int index)
        {
            int groups = GetActiveProcessorGroupCount();
            if (groups < 2) return;
            Thread.BeginThreadAffinity();
            ushort g = (ushort)(index % groups);
            int n = (int)GetActiveProcessorCount(g);
            var a = new GroupAffinity();
            a.Group = g;
            a.Mask = new UIntPtr(n >= 64 ? ulong.MaxValue : (1UL << n) - 1);
            SetThreadGroupAffinity(GetCurrentThread(), ref a, IntPtr.Zero);
        }
    }
}

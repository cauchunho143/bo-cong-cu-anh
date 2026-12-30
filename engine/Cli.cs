// Runs ImgToJpg's Engine without a window. Reads UTF-8 lines from stdin, reports on stdout (tab separated).
//   in : options line "mode quality overwrite threads", output folder line, then "source|root|subdir" per job, then "go"
//        later: "cancel", or end of input, stops the run
//   out: "job index state outsize target message" per change, then "end"
using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Text;
using System.Threading;

[assembly: AssemblyTitle("JpgEngine")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: System.Runtime.Versioning.TargetFramework(".NETFramework,Version=v4.8")]

namespace ImgToJpg
{
    static class Cli
    {
        static int Main()
        {
            var utf8 = new UTF8Encoding(false);
            var input = new StreamReader(Console.OpenStandardInput(), utf8);
            var output = new StreamWriter(Console.OpenStandardOutput(), utf8);
            output.AutoFlush = true;

            string[] opt = input.ReadLine().Split('\t');
            string outDir = input.ReadLine();
            var jobs = new List<Job>();
            for (string line; (line = input.ReadLine()) != "go"; )
            {
                if (line == null) return 2;
                string[] p = line.Split('\t');
                int index = jobs.Count;
                var job = new Job(p[0], p[2], p[1]);
                job.PropertyChanged += delegate(object s, System.ComponentModel.PropertyChangedEventArgs e)
                {
                    if (e.PropertyName != "Message") return;    // State is raised just before it
                    string msg = job.Message.Replace('\t', ' ').Replace('\r', ' ').Replace('\n', ' ');
                    lock (output) output.WriteLine("job\t" + index + "\t" + job.State + "\t" + job.OutSize + "\t" + job.Target + "\t" + msg);
                };
                jobs.Add(job);
            }

            var engine = new Engine(jobs, (SaveMode)int.Parse(opt[0]), outDir, int.Parse(opt[1]), opt[2] == "1", int.Parse(opt[3]));
            var done = new ManualResetEvent(false);
            engine.Completed += delegate { done.Set(); };
            var listen = new Thread(delegate() { input.ReadLine(); engine.Cancel(); });
            listen.IsBackground = true;
            listen.Start();
            engine.Start();
            done.WaitOne();
            lock (output) output.WriteLine("end");
            return 0;
        }
    }
}

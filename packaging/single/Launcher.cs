using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

internal static class Launcher
{
    private const string AppName = "Stream & Chat Recorder";
    private const string ExeName = "StreamChatRecorder.exe";
    private const string ArchiveRoot = "StreamChatRecorder/";
    private const string PayloadResource = "RecorderPayload.zip";
    private const string Receipt = ".payload-sha256";

    [STAThread]
    private static int Main(string[] args)
    {
        bool windowed = args.Length == 0 || args[0] == "--gui" || args[0] == "-g"
            || args[0] == "--tray" || args[0] == "--chat-gui";
        try
        {
            return StartRuntime(EnsureRuntime(), args, windowed);
        }
        catch (Exception error)
        {
            if (!(error is IOException) && !(error is UnauthorizedAccessException)
                && !(error is InvalidDataException) && !(error is System.ComponentModel.Win32Exception))
                throw;
            string language = Environment.GetEnvironmentVariable("STREAMCHATRECORDER_LOCALE");
            bool russian = string.IsNullOrWhiteSpace(language)
                ? CultureInfo.CurrentUICulture.TwoLetterISOLanguageName == "ru"
                : language.Equals("ru", StringComparison.OrdinalIgnoreCase)
                    || language.StartsWith("ru-", StringComparison.OrdinalIgnoreCase)
                    || language.StartsWith("ru_", StringComparison.OrdinalIgnoreCase);
            string message = russian
                ? "Не удалось подготовить Stream & Chat Recorder. Проверьте место на диске и скачайте EXE заново, если файл повреждён."
                : "Stream & Chat Recorder could not start. Check available disk space and download a fresh copy if the EXE is damaged.";
            if (windowed)
                MessageBox.Show(message + "\r\n\r\n" + error.Message, AppName,
                                MessageBoxButtons.OK, MessageBoxIcon.Error);
            else
            {
                using (var diagnostic = new StreamWriter(Console.OpenStandardError(),
                                                         new UTF8Encoding(false), 256, true))
                    diagnostic.WriteLine(message + " " + error.Message);
            }
            return 1;
        }
    }

    private static string ProfileDirectory()
    {
        string profile = Environment.GetEnvironmentVariable("STREAMCHATRECORDER_DATA_DIR");
        if (!string.IsNullOrWhiteSpace(profile))
            return Path.GetFullPath(profile);
        string local = Environment.GetEnvironmentVariable("LOCALAPPDATA");
        if (string.IsNullOrWhiteSpace(local))
            local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        return Path.GetFullPath(Path.Combine(local, "StreamChatRecorder"));
    }

    private static string EnsureRuntime()
    {
        string root = Path.Combine(ProfileDirectory(), "runtime");
        Directory.CreateDirectory(root);
        string identity = BuildInfo.Version + "-" + BuildInfo.PayloadSha256.Substring(0, 16);
        string key;
        using (SHA256 hash = SHA256.Create())
            key = Hex(hash.ComputeHash(Encoding.UTF8.GetBytes(Path.Combine(root, identity).ToUpperInvariant())));
        using (var mutex = new Mutex(false, @"Local\StreamChatRecorder.Bootstrap." + key))
        {
            try
            {
                if (!mutex.WaitOne(TimeSpan.FromMinutes(2)))
                    throw new IOException("Timed out waiting for another launcher to prepare the runtime.");
            }
            catch (AbandonedMutexException)
            {
                // An interrupted extraction may have left a staging directory.
                // The final directory is published only after extraction completes.
            }
            try
            {
                string target = Path.Combine(root, identity);
                for (int repair = 1; PathExists(target); repair++)
                {
                    if (IsReady(target))
                        return target;
                    target = Path.Combine(root, identity + "-repair-" + repair.ToString(CultureInfo.InvariantCulture));
                }
                Extract(target);
                return target;
            }
            finally
            {
                mutex.ReleaseMutex();
            }
        }
    }

    private static bool PathExists(string path)
    {
        return File.Exists(path) || Directory.Exists(path);
    }

    private static bool IsReady(string target)
    {
        string receipt = Path.Combine(target, Receipt);
        return File.Exists(receipt)
            && new FileInfo(receipt).Length == BuildInfo.PayloadSha256.Length
            && File.ReadAllText(receipt) == BuildInfo.PayloadSha256
            && File.Exists(Path.Combine(target, ExeName))
            && File.Exists(Path.Combine(target, "_internal", "qml", "Main.qml"))
            && File.Exists(Path.Combine(target, "_internal", "PySide6", "Qt6Core.dll"));
    }

    private static void Extract(string target)
    {
        // Qt plugin paths can be long. Keep the temporary name compact as well.
        string stage = Path.Combine(Path.GetDirectoryName(target), "_" + Path.GetRandomFileName());
        Directory.CreateDirectory(stage);
        try
        {
            using (Stream payload = Assembly.GetExecutingAssembly().GetManifestResourceStream(PayloadResource))
            using (SHA256 hash = SHA256.Create())
            {
                if (payload == null || Hex(hash.ComputeHash(payload)) != BuildInfo.PayloadSha256)
                    throw new InvalidDataException("The embedded runtime does not match its checksum.");

                payload.Position = 0;
                string prefix = stage + Path.DirectorySeparatorChar;
                using (var zip = new ZipArchive(payload, ZipArchiveMode.Read, true))
                {
                    foreach (ZipArchiveEntry entry in zip.Entries)
                        ExtractEntry(entry, prefix);
                }
            }
            File.WriteAllText(Path.Combine(stage, Receipt), BuildInfo.PayloadSha256, Encoding.ASCII);
            if (!IsReady(stage))
                throw new InvalidDataException("The embedded runtime is incomplete.");
            Directory.Move(stage, target);
        }
        finally
        {
            if (Directory.Exists(stage))
                TryRemoveStage(stage);
        }
    }

    private static void ExtractEntry(ZipArchiveEntry entry, string prefix)
    {
        string name = entry.FullName;
        if (!name.StartsWith(ArchiveRoot, StringComparison.Ordinal))
            throw new InvalidDataException("Unexpected top-level directory in the embedded runtime.");
        string relative = name.Substring(ArchiveRoot.Length);
        if (relative.Equals(Receipt, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("The embedded runtime contains a reserved file.");
        foreach (string part in relative.Split('/'))
        {
            if (part.Length == 0 || part.EndsWith(".", StringComparison.Ordinal)
                || part.EndsWith(" ", StringComparison.Ordinal)
                || part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 || IsWindowsDevice(part))
                throw new InvalidDataException("Invalid file path in the embedded runtime.");
        }
        string output = Path.GetFullPath(Path.Combine(prefix, relative.Replace('/', Path.DirectorySeparatorChar)));
        if (!output.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("File path escapes the embedded runtime.");
        Directory.CreateDirectory(Path.GetDirectoryName(output));
        using (Stream input = entry.Open())
        using (var file = new FileStream(output, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            input.CopyTo(file);
    }

    private static bool IsWindowsDevice(string name)
    {
        string stem = name.Split('.')[0].TrimEnd(' ').ToUpperInvariant();
        if (stem == "CON" || stem == "PRN" || stem == "AUX" || stem == "NUL")
            return true;
        return stem.Length == 4 && (stem.StartsWith("COM", StringComparison.Ordinal)
            || stem.StartsWith("LPT", StringComparison.Ordinal)) && "123456789¹²³".Contains(stem.Substring(3));
    }

    private static void TryRemoveStage(string stage)
    {
        try
        {
            Directory.Delete(stage, true);
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    private static int StartRuntime(string runtime, string[] arguments, bool windowed)
    {
        var start = new ProcessStartInfo(Path.Combine(runtime, ExeName))
        {
            Arguments = BuildCommandLine(arguments),
            WorkingDirectory = runtime,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = !windowed,
            RedirectStandardError = !windowed,
        };
        start.EnvironmentVariables["STREAMCHATRECORDER_AUTO_TOOLS"] = "1";
        start.EnvironmentVariables["STREAMCHATRECORDER_BOOTSTRAP_EXE"] = Assembly.GetExecutingAssembly().Location;
        using (Process child = Process.Start(start))
        {
            if (child == null)
                throw new IOException("The recorder process could not be started.");
            if (windowed)
                return 0;
            Task output = child.StandardOutput.BaseStream.CopyToAsync(Console.OpenStandardOutput());
            Task errors = child.StandardError.BaseStream.CopyToAsync(Console.OpenStandardError());
            child.WaitForExit();
            Task.WaitAll(output, errors);
            return child.ExitCode;
        }
    }

    private static string BuildCommandLine(string[] arguments)
    {
        var command = new StringBuilder();
        foreach (string argument in arguments)
        {
            if (command.Length != 0)
                command.Append(' ');
            command.Append('"');
            int backslashes = 0;
            foreach (char character in argument)
            {
                if (character == '\\')
                {
                    backslashes++;
                    continue;
                }
                command.Append('\\', character == '"' ? backslashes * 2 + 1 : backslashes);
                command.Append(character);
                backslashes = 0;
            }
            command.Append('\\', backslashes * 2);
            command.Append('"');
        }
        return command.ToString();
    }

    private static string Hex(byte[] bytes)
    {
        return BitConverter.ToString(bytes).Replace("-", "").ToLowerInvariant();
    }
}

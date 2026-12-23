// TsarLaunch: the installed runtime's one launcher (P49-24). room.install compiles this file with the in-box csc to
// <install root>\tsar_launch.exe; every task names that exe, so launch needs no WSH, no VBScript and no PowerShell (a stock Windows
// has no .vbs engine on some builds, and a .vbs task never ran there). It is a /target:winexe: no console and no dialog.
//
// Verbs (the last argument of each is the log file, absolute, as the tasks pass it):
//   run-room <room id> <log>                 python -u -m room --room <id>
//   run-switchboard <log>                    python -u -m room.host, or -m room.switchboard from a version that predates room\host.py
//   restart-room <room id> <status> <log>    python -u -m room.room_tasks restart <id> --status-file <status>
//   restart-switchboard <receipt> <log>      python -u -m room.switchboard_restart run --receipt-file <receipt>
//   --selftest                               prints this exe's own sha256 and exits 0 (room.install runs it before publishing)
// It is the .vbs launchers' logic, unchanged: <root> is this exe's folder; <root>\current.txt names one 40-hex version whose folder
// has INSTALLED_REF (else exit 3); <root>\python.txt names the interpreter room.install recorded (else exit 4); the working directory is
// the version folder; the child is `cmd.exe /c "<command> >> "<log>" 2>&1"`, hidden, WAITED on, and its exit code is this exe's. A
// refused argument (wrong count, a quote, a bad room id) is exit 2; a child that cannot start is exit 5. It never falls back to a checkout.
// <root>\path.txt is optional: when it exists it must be one line of absolute existing folders joined by ';' (else exit 6, never skipped),
// and the child's PATH gets them in front. No file, no change to the child's environment.
// tsar's daemon gets PYTHONMALLOC=malloc (G98 B pilot: shared by every installed room, so only tsar). Every launch appends START and
// EXIT lines to the log: "run_room <stamp> <id> START" for run-room, "<verb> <stamp> [<id>] START" for the rest, never argv or
// config, except that an exit 4 first logs the interpreter path python.txt named ("REFUSED INTERPRETER [<path>]"). A call with the wrong argument count has no log path: it exits 2 unlogged, and a log that cannot be opened is skipped,
// never a reason to fail the launch. The in-box csc is C# 5: no interpolation, no ?., no expression bodies.
using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;

public static class TsarLaunch
{
    static string logFile;
    static string logName;
    static string logWho;

    public static int Main(string[] args)
    {
        if (args.Length == 1 && args[0] == "--selftest") return SelfTest();
        if (args.Length == 0) return 2;
        string verb = args[0];
        int count = args.Length - 1;
        string roomId = null, python, command = null, root, sha, versionDir;
        if (verb == "run-room" && count == 2) { roomId = args[1]; logFile = args[2]; logName = "run_room"; }
        else if (verb == "run-switchboard" && count == 1) { logFile = args[1]; logName = "run_switchboard"; }
        else if (verb == "restart-room" && count == 3) { roomId = args[1]; logFile = args[3]; logName = "restart_room"; }
        else if (verb == "restart-switchboard" && count == 2) { logFile = args[2]; logName = "restart_switchboard"; }
        else return 2;
        logWho = roomId != null && IsRoomId(roomId) ? roomId : (roomId != null ? "?" : null);
        Log("START");
        for (int i = 1; i < args.Length; i++) if (args[i].IndexOf('"') >= 0) return Finish(2);
        if (roomId != null && !IsRoomId(roomId)) return Finish(2);
        root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
        sha = FirstLine(root + "\\current.txt");
        if (!Regex.IsMatch(sha, "^[0-9a-f]{40}$")) return Finish(3);
        versionDir = root + "\\" + sha;
        if (!File.Exists(versionDir + "\\INSTALLED_REF")) return Finish(3);
        python = FirstLine(root + "\\python.txt");
        if (!Regex.IsMatch(python, "^[A-Za-z]:\\\\[^\"]+$") || !File.Exists(python))
        {
            Log("REFUSED INTERPRETER [" + python + "]");
            return Finish(4);
        }
        string extraPath = null;
        if (File.Exists(root + "\\path.txt"))
        {
            extraPath = PathDirs(root + "\\path.txt");
            if (extraPath == null) return Finish(6);
        }
        string q = "\"" + python + "\" -u -m ";
        if (verb == "run-room") command = q + "room --room " + roomId;
        else if (verb == "run-switchboard")
            command = q + (File.Exists(versionDir + "\\room\\host.py") ? "room.host" : "room.switchboard");
        else if (verb == "restart-room")
            command = q + "room.room_tasks restart " + roomId + " --status-file \"" + args[2] + "\"";
        else command = q + "room.switchboard_restart run --receipt-file \"" + args[1] + "\"";
        ProcessStartInfo start = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "cmd.exe"),
            "/c \"" + command + " >> \"" + logFile + "\" 2>&1\"");
        start.UseShellExecute = false;
        start.CreateNoWindow = true;
        start.WorkingDirectory = versionDir;
        if (verb == "run-room" && roomId == "tsar") start.EnvironmentVariables["PYTHONMALLOC"] = "malloc";
        if (extraPath != null)
            start.EnvironmentVariables["PATH"] = extraPath + ";" + (Environment.GetEnvironmentVariable("PATH") ?? "");
        try
        {
            using (Process child = Process.Start(start))
            {
                child.WaitForExit();
                return Finish(child.ExitCode);
            }
        }
        catch (Exception)
        {
            return Finish(5);
        }
    }

    static int SelfTest()
    {
        using (FileStream stream = File.OpenRead(Assembly.GetExecutingAssembly().Location))
        using (SHA256 hash = SHA256.Create())
        {
            Console.Out.WriteLine(BitConverter.ToString(hash.ComputeHash(stream)).Replace("-", "").ToLowerInvariant());
        }
        return 0;
    }

    static int Finish(int code)
    {
        Log("EXIT " + code.ToString(CultureInfo.InvariantCulture));
        return code;
    }

    static void Log(string text)
    {
        try
        {
            using (FileStream stream = new FileStream(logFile, FileMode.Append, FileAccess.Write, FileShare.ReadWrite))
            using (StreamWriter writer = new StreamWriter(stream, Encoding.ASCII))
            {
                string who = logWho == null ? "" : " " + logWho;
                writer.Write(logName + " " + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture) + who + " " + text + "\r\n");
            }
        }
        catch (Exception)
        {
        }
    }

    // <root>\path.txt (P49 preview Setup): one line of absolute folders joined by ';' that the child's PATH gets in front, so a private Git
    // found by an absolute path is on PATH for a Task Scheduler launch with no user PATH edit. -> the line, or null when it is not valid:
    // one non-empty line, every folder an absolute drive path with no quote that exists. A missing file never reaches here.
    static string PathDirs(string path)
    {
        string text;
        try { text = File.ReadAllText(path).Trim(); }
        catch (Exception) { return null; }
        if (text.Length == 0 || text.Length > 2048 || text.IndexOf('\n') >= 0) return null;
        foreach (string dir in text.Split(';'))
            if (!Regex.IsMatch(dir, "^[A-Za-z]:\\\\[^\"%<>{}|*?]+$") || !Directory.Exists(dir)) return null;     // no quote or unresolved placeholder
        return text;
    }

    static string FirstLine(string path)
    {
        try
        {
            using (StreamReader reader = new StreamReader(path))
            {
                string line = reader.ReadLine();
                return line == null ? "" : line.Trim();
            }
        }
        catch (Exception)
        {
            return "";
        }
    }

    static bool IsRoomId(string value)
    {
        return Regex.IsMatch(value, "^[a-z][a-z0-9_]{0,63}$");
    }
}

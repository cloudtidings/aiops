// Analyzes the real KQL in this repository with the same parser and binder that Kusto tools use.
// Tables come from fabric/schema.kql and the .create-merge commands in the files themselves. Azure Monitor
// shortcuts are external tables, declared here with only the columns the functions require.
// Usage: dotnet run --project tests/kql_check -- <repo root> [external table names to omit...].
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using Kusto.Language;
using Kusto.Language.Symbols;

internal static class Program
{
    private sealed record FunctionDef(string Name, string Parameters, string Body, string File);

    private static readonly (string Name, string Columns)[] ExternalTables =
    {
        ("AppTraces", "TimeGenerated: datetime, Message: string"),
        ("AppRequests", "TimeGenerated: datetime, DurationMs: real, Success: bool"),
        ("ContainerLogV2", "TimeGenerated: datetime, LogMessage: string"),
        ("AppEvents", "TimeGenerated: datetime"),
        ("AppPageViews", "TimeGenerated: datetime"),
        ("AppBrowserTimings", "TimeGenerated: datetime"),
        ("AppDependencies", "TimeGenerated: datetime"),
        ("AppExceptions", "TimeGenerated: datetime"),
    };

    public static int Main(string[] args)
    {
        var root = args.Length > 0 ? args[0] : ".";
        var files = new[] { "fabric/schema.kql", "fabric/aiops-monitoring.kql", "fabric/sre-agent.kql", "fabric/rum-mirror.kql" };
        var tables = new List<Symbol>();
        var functions = new List<FunctionDef>();
        foreach (var file in files)
        {
            var text = File.ReadAllText(Path.Combine(root, file));
            foreach (var command in Commands(text))
            {
                var table = Regex.Match(command, @"^\.create(?:-merge)? table (\w+)\s*\((.*)\)\s*$", RegexOptions.Singleline);
                if (table.Success)
                {
                    tables.Add(new TableSymbol(table.Groups[1].Value, "(" + table.Groups[2].Value + ")"));
                    continue;
                }
                // schema.kql only supplies the raw tables; its dashboard functions depend on views that are not loaded here.
                var function = file.EndsWith("schema.kql") ? null : ParseFunction(command, file);
                if (function != null) functions.Add(function);
            }
        }
        foreach (var (name, columns) in ExternalTables)
            if (!args.Skip(1).Contains(name))
                tables.Add(new ExternalTableSymbol(name, "(" + columns + ")"));

        var members = new List<Symbol>(tables);
        foreach (var f in functions)
            members.Add(new FunctionSymbol(f.Name, "(" + f.Parameters + ")", "{\n" + f.Body + "\n}", (string?)null));
        var database = new DatabaseSymbol("AIops", members);
        var globals = GlobalState.Default.WithCluster(new ClusterSymbol("aiops", database)).WithDatabase(database);

        var result = new SortedDictionary<string, object>();
        var failures = new List<string>();
        foreach (var f in functions)
        {
            var query = (f.Parameters.Trim().Length > 0 ? "declare query_parameters(" + f.Parameters + ");\n" : "") + f.Body;
            var code = KustoCode.ParseAndAnalyze(query, globals);
            var errors = code.GetDiagnostics()
                .Where(d => d.Severity == "Error")
                .Select(d => d.Message)
                .ToList();
            var columns = new List<string[]>();
            if (code.ResultType is TableSymbol table)
                columns = table.Columns.Select(c => new[] { c.Name, c.Type.Name }).ToList();
            result[f.Name] = new { file = f.File, errors, columns };
            failures.AddRange(errors.Select(e => $"{f.File}: {f.Name}: {e}"));
            if (columns.Count == 0 && errors.Count == 0) failures.Add($"{f.File}: {f.Name}: the function does not return a table.");
        }

        Console.Out.Write(JsonSerializer.Serialize(new { functions = result, tables = tables.Select(t => t.Name).OrderBy(n => n).ToList() }));

        // Fail closed: any binding error, or a function that did not produce a table, is a non-zero exit with the
        // messages on stderr, so a broken definition can never pass as "analyzed".
        foreach (var failure in failures) Console.Error.WriteLine(failure);
        return failures.Count == 0 ? 0 : 2;
    }

    // A command starts at a line that begins with a dot and runs to the next such line. Comment-only lines are dropped.
    private static IEnumerable<string> Commands(string text)
    {
        var current = new StringBuilder();
        foreach (var raw in text.Replace("\r\n", "\n").Split('\n'))
        {
            if (raw.StartsWith('.'))
            {
                if (current.Length > 0) yield return current.ToString().Trim();
                current.Clear();
            }
            if (current.Length == 0 && !raw.StartsWith('.')) continue;
            if (raw.TrimStart().StartsWith("//")) continue;
            current.AppendLine(raw);
        }
        if (current.Length > 0) yield return current.ToString().Trim();
    }

    private static FunctionDef? ParseFunction(string command, string file)
    {
        var head = Regex.Match(command, @"^\.create-or-alter function\s+");
        if (!head.Success) return null;
        var index = head.Length;
        if (command.AsSpan(index).StartsWith("with"))
        {
            var open = command.IndexOf('(', index);
            index = FindMatching(command, open) + 1;
            while (char.IsWhiteSpace(command[index])) index++;
        }
        var nameEnd = command.IndexOf('(', index);
        var name = command[index..nameEnd].Trim();
        var parametersEnd = FindMatching(command, nameEnd);
        var parameters = command[(nameEnd + 1)..parametersEnd];
        var bodyStart = command.IndexOf('{', parametersEnd);
        var bodyEnd = FindMatching(command, bodyStart);
        return new FunctionDef(name, parameters, command[(bodyStart + 1)..bodyEnd], file);
    }

    private static int FindMatching(string s, int open)
    {
        var depth = 0;
        for (var i = open; i < s.Length; i++)
        {
            var c = s[i];
            if (c == '\'' || c == '"')
            {
                for (i++; i < s.Length && s[i] != c; i++)
                    if (s[i] == '\\') i++;
                continue;
            }
            if (c == '/' && i + 1 < s.Length && s[i + 1] == '/')
            {
                while (i < s.Length && s[i] != '\n') i++;
                continue;
            }
            if (c == '(' || c == '{' || c == '[') depth++;
            else if (c == ')' || c == '}' || c == ']')
            {
                depth--;
                if (depth == 0) return i;
            }
        }
        throw new InvalidOperationException("Unbalanced brackets in a KQL command.");
    }
}

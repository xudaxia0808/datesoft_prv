using System;
using System.IO;
using System.Drawing;
using System.Reflection;
using System.IO.Compression;
using System.Diagnostics;
using System.Windows.Forms;

[assembly: AssemblyTitle("数据柜安装向导")]
[assembly: AssemblyProduct("数据柜")]
[assembly: AssemblyVersion("1.0.0.0")]

class Setup : Form {
    readonly RadioButton client = new RadioButton();
    readonly RadioButton server = new RadioButton();
    readonly Button install = new Button();
    readonly Label state = new Label();
    readonly CheckBox launch = new CheckBox();
    readonly string parent = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Programs","DataCabinet");
    static readonly Color blue = Color.FromArgb(22,89,237);

    Setup() {
        Text = "数据柜  ·  安装向导";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        Font = new Font("Microsoft YaHei UI",10);
        StartPosition = FormStartPosition.CenterScreen;
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(520,370);
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        BackColor = Color.White;
        ForeColor = Color.FromArgb(20,35,60);
        Label title = new Label {Text="数据柜     Windows 版",Font=new Font(Font.FontFamily,18,FontStyle.Bold),ForeColor=blue};
        title.SetBounds(28,24,460,48);
        client.Text="客户端    搜索、上传与下载数据集";
        client.SetBounds(32,85,470,36);
        client.Checked=true;
        server.Text="服务端    仅安装在存储电脑上";
        server.SetBounds(32,125,470,36);
        state.Text="为当前 Windows 用户安装并创建桌面快捷方式。\r\n"+parent;
        state.SetBounds(32,180,458,75);
        launch.Text="安装后打开";
        launch.Checked=true;
        launch.SetBounds(32,283,185,40);
        install.Text="安装";
        install.FlatStyle=FlatStyle.Flat;
        install.BackColor=blue;
        install.ForeColor=Color.White;
        install.SetBounds(317,279,165,48);
        install.Click += Install;
        Controls.AddRange(new Control[]{title,client,server,state,launch,install});
    }

    static void Unpack(string root) {
        Directory.CreateDirectory(root);
        using(Stream s=Assembly.GetExecutingAssembly().GetManifestResourceStream("cabinet.zip"))
        using(ZipArchive z=new ZipArchive(s,ZipArchiveMode.Read)) {
            foreach(ZipArchiveEntry entry in z.Entries) {
                string dest=Path.GetFullPath(Path.Combine(root,entry.FullName));
                if (!dest.StartsWith(Path.GetFullPath(root)+Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("安装包内容异常");
                if (entry.Name.Length==0) continue;
                Directory.CreateDirectory(Path.GetDirectoryName(dest));
                entry.ExtractToFile(dest,false);
            }
        }
        if (!File.Exists(Path.Combine(root,"DataCabinet.exe"))) throw new InvalidDataException("主程序缺失");
    }

    void Install(object sender,EventArgs args) {
        install.Enabled=false;
        server.Enabled=client.Enabled=false;
        state.Text="正在解压程序文件，请稍候…";
        Refresh();
        try {
            string root=Path.Combine(parent,"app-"+Assembly.GetExecutingAssembly().GetName().Version.ToString(3));
            if (Directory.Exists(root)) root+="-"+Guid.NewGuid().ToString("N").Substring(0,8);
            Unpack(root);
            string exe=Path.Combine(root,"DataCabinet.exe");
            string options=server.Checked?"--server":"";
            string title=server.Checked?"数据柜服务端":"数据柜";
            dynamic shell=Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
            string desktop=Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            string lnk=Path.Combine(desktop,title+".lnk");
            if (File.Exists(lnk)) lnk=Path.Combine(desktop,title+"-"+Path.GetFileName(root)+".lnk");
            dynamic shortcut=shell.CreateShortcut(lnk);
            shortcut.TargetPath=exe;
            shortcut.Arguments=options;
            shortcut.WorkingDirectory=root;
            shortcut.Save();
            if(launch.Checked) Process.Start(new ProcessStartInfo(exe,options){WorkingDirectory=root});
            MessageBox.Show(title+"已安装，桌面快捷方式已创建。","数据柜");
            Close();
        } catch(Exception e) {
            state.Text="未完成安装。"+e.Message;
            server.Enabled=client.Enabled=install.Enabled=true;
        }
    }

    [STAThread] static int Main(string[] args) {
        if(args.Length==2 && args[0]=="--verify") {
            if (Directory.Exists(args[1]) || !Path.IsPathRooted(args[1])) return 2;
            try { Unpack(args[1]); return 0; } catch { return 1; }
        }
        Application.EnableVisualStyles();
        Application.Run(new Setup());
        return 0;
    }
}

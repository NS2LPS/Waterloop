// Client local OPC DA, .NET Framework 2.0 ou 4.x, compilation x86.
// Interface standard : OPC Data Access Custom Interface 2.05A.
// Seule lecture de donnees : IOPCSyncIO.Read(OPC_DS_CACHE).
using System;
using System.Globalization;
using System.Collections.Generic;
using System.Text.RegularExpressions;
using System.Runtime.InteropServices;
using System.Threading;
using System.IO;
using System.Net;
using System.Text;

[ComImport, Guid("39C13A4D-011E-11D0-9675-0020AFD8ADB3"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IOPCServer {
    [PreserveSig] int AddGroup([MarshalAs(UnmanagedType.LPWStr)] string name,
        int active, int interval, int client, IntPtr bias, IntPtr deadband,
        int locale, out int handle, out int revised, ref Guid iid,
        [MarshalAs(UnmanagedType.IUnknown)] out object group);
    [PreserveSig] int GetErrorString(int hr, int locale, out IntPtr message);
    [PreserveSig] int GetGroupByName([MarshalAs(UnmanagedType.LPWStr)] string name,
                                     ref Guid iid, out IntPtr result);
    [PreserveSig] int GetStatus(out IntPtr status);
    [PreserveSig] int RemoveGroup(int handle, int force);
}

[StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode, Pack=4)]
struct ItemDef {
    [MarshalAs(UnmanagedType.LPWStr)] public string path;
    [MarshalAs(UnmanagedType.LPWStr)] public string name;
    public int active, client, size;
    public IntPtr blob;
    public short requested, reserved;
}

[ComImport, Guid("39C13A54-011E-11D0-9675-0020AFD8ADB3"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IOPCItemMgt {
    [PreserveSig] int AddItems(int count, [In] ref ItemDef item,
                              out IntPtr results, out IntPtr errors);
}
[ComImport, Guid("39C13A52-011E-11D0-9675-0020AFD8ADB3"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IOPCSyncIO {
    [PreserveSig] int Read(int source, int count, [In] ref int serverHandle,
                          out IntPtr values, out IntPtr errors);
}

class Lecture {
    const string ProgId="SV.OPCDAServer.1";
    const int Cache=1;
    static string[] ids, tags, units;

    // Fichier local independant de l'application Linux.
    static void LoadSensors() {
        List<string> names=new List<string>();
        List<string> addresses=new List<string>();
        List<string> labels=new List<string>();
        string[] lines=File.ReadAllLines("emetteur.ini",new UTF8Encoding(false,true));
        for (int i=0;i<lines.Length;i++) {
            string line=lines[i].Trim();
            if (line.Length==0 || line.StartsWith("#") || line.StartsWith(";")) continue;
            string[] fields=line.Split('=',';');
            string error="emetteur.ini, ligne "+(i+1).ToString(inv)+" : ";
            if (fields.Length!=3) throw new FormatException(error+"nom = adresse OPC ; unite attendu.");
            string name=fields[0].Trim().ToUpperInvariant();
            string address=fields[1].Trim();
            string unit=fields[2].Trim();
            if (!Regex.IsMatch(name,@"^[A-Z0-9_][A-Z0-9_-]{0,19}$") || name=="GLOBAL" || names.Contains(name))
                throw new FormatException(error+"nom invalide ou en double.");
            if (address.Length==0 || address.Length>512 || Regex.IsMatch(address,"[\\x00-\\x1f\"]|^[+@-]"))
                throw new FormatException(error+"adresse OPC invalide.");
            if (unit.Length==0 || unit.Length>40 || Regex.IsMatch(unit,"[\\x00-\\x1f\"]|^[+@]|^-."))
                throw new FormatException(error+"unite invalide.");
            names.Add(name);
            addresses.Add(address);
            labels.Add(unit);
        }
        if (names.Count==0) throw new FormatException("emetteur.ini : aucune mesure.");
        tags=names.ToArray();
        ids=addresses.ToArray();
        units=labels.ToArray();
    }
    static readonly CultureInfo inv=CultureInfo.InvariantCulture;
    [DllImport("oleaut32.dll")] static extern int VariantClear(IntPtr variant);

    static void Check(int hr) {
        if (hr<0) throw new COMException("Echec OPC",hr);
    }
    static string Error(Exception e) {
        return "0x"+Marshal.GetHRForException(e).ToString("X8")+" "+e.Message;
    }
    static void Free(IntPtr p) {
        if (p!=IntPtr.Zero) Marshal.FreeCoTaskMem(p);
    }
    static int Add(IOPCItemMgt items, int i) {
        ItemDef def=new ItemDef();
        def.path=""; def.name=ids[i]; def.active=1; def.client=i+1;
        IntPtr result=IntPtr.Zero, err=IntPtr.Zero;
        bool valid=false;
        try {
            Check(items.AddItems(1,ref def,out result,out err));
            if (err==IntPtr.Zero) throw new Exception("Etat de l'item absent");
            Check(Marshal.ReadInt32(err));
            if (result==IntPtr.Zero) throw new Exception("Reponse vide");
            valid=true;
            return Marshal.ReadInt32(result);
        } finally {
            // OPCITEMRESULT x86 : pBlob a l'octet 16.
            if (valid) Free(Marshal.ReadIntPtr(result,16));
            Free(result); Free(err);
        }
    }

    static string ReadCache(IOPCSyncIO reader, int handle, out int quality,
                            out string sourceTime) {
        quality=-1; sourceTime="";
        IntPtr state=IntPtr.Zero, err=IntPtr.Zero, variant=IntPtr.Zero;
        try {
            Check(reader.Read(Cache,1,ref handle,out state,out err));
            if (err==IntPtr.Zero) throw new Exception("Etat de lecture absent");
            Check(Marshal.ReadInt32(err));
            if (state==IntPtr.Zero) throw new Exception("Reponse vide");
            // OPCITEMSTATE x86 : FILETIME a 4, qualite a 12, VARIANT a 16.
            variant=new IntPtr(state.ToInt64()+16);
            quality=Marshal.ReadInt16(state,12)&65535;
            long ts=Marshal.ReadInt64(state,4);
            if (ts>0 && ts<=2650467743999999999L)
                sourceTime=DateTime.FromFileTimeUtc(ts).ToString("o",inv);
            if ((quality&192)!=192) return "";
            object v=Marshal.GetObjectForNativeVariant(variant);
            if (v==null) return "";
            int type=(int)Type.GetTypeCode(v.GetType());
            if (type<(int)TypeCode.SByte || type>(int)TypeCode.Decimal) return "";
            double n=Convert.ToDouble(v,inv);
            if (Double.IsNaN(n) || Double.IsInfinity(n)) return "";
            return Convert.ToString(v,inv);
        } finally {
            if (variant!=IntPtr.Zero) VariantClear(variant);
            Free(state); Free(err);
        }
    }

    static readonly ManualResetEvent stop = new ManualResetEvent(false);
    static string Post(Uri destination, string tag, string value, int quality,
                       string read, string opc) {
        // Les seuls champs variables sont des nombres, des dates ISO et un nom valide par LoadSensors.
        string json = "{\"sensor\":\"" + tag + "\",\"value\":\"" + value +
            "\",\"qualite_opc\":" + quality.ToString(inv) + ",\"lecture_utc\":\"" +
            read + "\",\"horodatage_opc_utc\":" + (opc=="" ? "null" : "\""+opc+"\"") + "}";
        byte[] bytes=Encoding.UTF8.GetBytes(json);
        HttpWebRequest req=(HttpWebRequest)WebRequest.Create(destination);
        req.Method="POST";
        req.ContentType="application/json; charset=utf-8";
        req.Proxy=null;
        req.AllowAutoRedirect=false;
        req.KeepAlive=false;
        req.Timeout=5000;
        req.ReadWriteTimeout=5000;
        req.ContentLength=bytes.Length;
        try {
            using (Stream stream=req.GetRequestStream()) {
                stream.Write(bytes,0,bytes.Length);
            }
            using (HttpWebResponse response=(HttpWebResponse)req.GetResponse()) {
                int code=(int)response.StatusCode;
                return code==200 ? "OK" : "HTTP_"+code.ToString(inv);
            }
        } catch(WebException e) {
            HttpWebResponse response=e.Response as HttpWebResponse;
            if(response==null) return "erreur_reseau";
            using (response) { return "HTTP_"+((int)response.StatusCode).ToString(inv); }
        } catch(IOException) { return "erreur_reseau"; }
    }

    static void Save(string row) {
        try {
            Directory.CreateDirectory("journal");
            string filename="journal/mesures-"+DateTime.Now.ToString("yyyyMMdd",inv)+".csv";
            using (StreamWriter csv=new StreamWriter(filename,true,Encoding.UTF8)) {
                if (csv.BaseStream.Length==0)
                    csv.WriteLine("lecture_utc;variable;valeur;unite;qualite_opc;horodatage_opc_utc;envoi");
                csv.WriteLine(row);
            }
        } catch (Exception e) {
            Console.WriteLine("Journal local indisponible : "+Error(e));
        }
    }

    // Une connexion locale par cycle. Un redemarrage de PcVue ne bloque pas les suivants.
    static int Cycle(Uri destination) {
        object app=null, group=null;
        IOPCServer server=null;
        bool added=false;
        int handle=0;
        try {
            Type t=Type.GetTypeFromProgID(ProgId,true);
            app=Activator.CreateInstance(t);
            server=(IOPCServer)app;
            Guid iid=typeof(IOPCItemMgt).GUID;
            int rate;
            Check(server.AddGroup("Lecture_"+Guid.NewGuid().ToString("N"),1,
                1000,1,IntPtr.Zero,IntPtr.Zero,0,out handle,out rate,ref iid,out group));
            added=true;
            IOPCItemMgt items=(IOPCItemMgt)group;
            IOPCSyncIO reader=(IOPCSyncIO)group;
            int[] handles=new int[ids.Length];
            bool[] ready=new bool[ids.Length];
            for (int i=0;i<ids.Length;i++) {
                try { handles[i]=Add(items,i); ready[i]=true; }
                catch(Exception e) { Console.WriteLine(ids[i]+" indisponible : "+Error(e)); }
            }
            if (stop.WaitOne((int)Math.Min(15000L,Math.Max(3000L,2L*rate)),false)) return 0;
            int sent=0;
            string[] values=new string[ids.Length], times=new string[ids.Length], stamps=new string[ids.Length];
            int[] qualities=new int[ids.Length];
            for (int i=0;i<ids.Length;i++) {
                times[i]=DateTime.UtcNow.ToString("o",inv);
                qualities[i]=-1;
                if(!ready[i]) continue;
                try { values[i]=ReadCache(reader,handles[i],out qualities[i],out stamps[i]); }
                catch(Exception e) { Console.WriteLine(ids[i]+" erreur de lecture : "+Error(e)); }
            }
            for (int i=0;i<ids.Length;i++) {
                string tag=tags[i];
                string state=ready[i]?"lecture_invalide":"ajout_impossible";
                string value=values[i] ?? "";
                string unit=units[i];
                if (value.Length>0) {
                    state=destination==null ? "sans_envoi" :
                        Post(destination, tag, value, qualities[i], times[i], stamps[i]);
                    if(state=="OK" || state=="sans_envoi") sent++;
                }
                Console.WriteLine(times[i]+" "+tag+" "+value+" "+unit+" : "+state);
                Save(times[i]+";"+ids[i]+";"+value.Replace('.',',')+";"+unit+";"+
                    (qualities[i]<0?"":qualities[i].ToString(inv))+";"+stamps[i]+";"+state);
            }
            return sent;
        } finally {
            if (group!=null && Marshal.IsComObject(group)) Marshal.FinalReleaseComObject(group);
            if (added) {
                try { Check(server.RemoveGroup(handle,0)); }
                catch(Exception e) { Console.WriteLine("Fermeture du groupe : "+Error(e)); }
            }
            if (app!=null && Marshal.IsComObject(app)) Marshal.FinalReleaseComObject(app);
        }
    }

    [MTAThread]
    static int Main(string[] args) {
        if (IntPtr.Size!=4 || Marshal.SizeOf(typeof(ItemDef))!=28) {
            Console.WriteLine("Compilation 32 bits requise."); return 1;
        }
        Directory.SetCurrentDirectory(AppDomain.CurrentDomain.BaseDirectory);
        try { LoadSensors(); }
        catch(Exception e) {
            Console.WriteLine("Lecture impossible de emetteur.ini : "+e.Message);
            return 1;
        }
        Console.WriteLine("Mesures : "+String.Join(", ",tags));
        Console.WriteLine("1 - Lecture locale sans envoi");
        Console.WriteLine("2 - Lire et envoyer une fois");
        Console.WriteLine("3 - Lire et envoyer chaque minute (Ctrl+C pour quitter)");
        string mode=args.Length==1 ? args[0] : Console.ReadLine();
        if (mode!="1" && mode!="2" && mode!="3") return 1;
        Uri destination=null;
        if (mode!="1") {
            string url=File.Exists("destination.txt")?File.ReadAllText("destination.txt").Trim():"";
            if (!Uri.TryCreate(url,UriKind.Absolute,out destination) ||
                destination.Scheme!="http" || destination.Host=="serveur" ||
                destination.AbsolutePath!="/api/data" || destination.Query!="" ||
                destination.UserInfo!="" || destination.Fragment!="") {
                Console.WriteLine("Renseignez destination.txt avec http://nom-du-serveur:8082/api/data");
                return 1;
            }
            Console.WriteLine("Destination : "+destination.AbsoluteUri);
        }
        Console.CancelKeyPress+=delegate(object sender, ConsoleCancelEventArgs e) {
            e.Cancel=true; stop.Set();
        };
        bool created;
        using(Mutex mutex=new Mutex(true,@"Local\CollectePcVueLiquefacteur",out created)) {
            if(!created) { Console.WriteLine("Collecte deja active dans cette session."); return 2; }
            int sent=0;
            do {
                System.Diagnostics.Stopwatch timer=System.Diagnostics.Stopwatch.StartNew();
                try { sent=Cycle(destination); }
                catch(Exception e) { sent=0; Console.WriteLine("Erreur de collecte : "+Error(e)); }
                if(mode!="3") break;
                if (stop.WaitOne((int)Math.Max(1000L,60000L-timer.ElapsedMilliseconds),false)) break;
            } while (!stop.WaitOne(0,false));
            mutex.ReleaseMutex();
            return sent==ids.Length ? 0 : 3;
        }
    }
}

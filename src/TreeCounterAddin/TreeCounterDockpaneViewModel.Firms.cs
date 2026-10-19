using ArcGIS.Core.CIM;
using ArcGIS.Core.Data;
using ArcGIS.Core.Geometry;
using ArcGIS.Desktop.Core;
using ArcGIS.Desktop.Core.Geoprocessing;
using ArcGIS.Desktop.Framework;
using ArcGIS.Desktop.Framework.Threading.Tasks;
using ArcGIS.Desktop.Mapping;
using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Input;

namespace TreeCounterAddin
{
    // NASA FIRMS (Fire Information for Resource Management System) active-fire hotspots,
    // for cross-checking Land Clearing Detection results against real fire activity (a
    // common land-clearing method) and general karhutla monitoring. Uses FIRMS' Area API
    // (https://firms.modaps.eosdis.nasa.gov/api/area/) directly over HttpClient - a plain HTTPS
    // GET returning CSV, no arcpy/Python backend needed for the fetch itself. The MAP_KEY
    // is a free per-user token from firms.modaps.eosdis.nasa.gov, reused through ApiKeyStore
    // (same DPAPI-encrypted dictionary the AI Vision Validation keys already use, just
    // under its own "firms" entry) rather than a second credential store.
    internal partial class TreeCounterDockpaneViewModel
    {
        private static readonly HttpClient FirmsHttp = new() { Timeout = TimeSpan.FromSeconds(30) };

        private string _firmsMapKey;
        public string FirmsMapKey
        {
            get => _firmsMapKey;
            set
            {
                if (SetProperty(ref _firmsMapKey, value))
                {
                    _apiKeysByProvider["firms"] = value ?? "";
                    ApiKeyStore.Save(_apiKeysByProvider);
                }
            }
        }

        // "All Sources" is the recommended default - each satellite passes over at a
        // different time, so one alone can miss a fire the others catch. Originally ported
        // as VIIRS-only (3 sats) from the sgis mobile app's FirmsRefreshWorker, but a real
        // side-by-side test on this same real site (2026-08-26) found a genuine hotspot
        // that only MODIS caught - all 3 VIIRS satellites missed it entirely that day - so
        // MODIS is folded into the default merge too now, not just VIIRS.
        private const string AllViirsSource = "All Sources (VIIRS x3 + MODIS, recommended)";
        private static readonly string[] ViirsSources = { "VIIRS_SNPP_NRT", "VIIRS_NOAA20_NRT", "VIIRS_NOAA21_NRT" };
        private static readonly string[] AllSources = ViirsSources.Append("MODIS_NRT").ToArray();

        public ObservableCollection<string> FirmsSources { get; } = new(
            new[] { AllViirsSource }.Concat(AllSources));

        private string _selectedFirmsSource = AllViirsSource;
        public string SelectedFirmsSource
        {
            get => _selectedFirmsSource;
            set => SetProperty(ref _selectedFirmsSource, value);
        }

        // The API itself caps one request at 10 days - longer ranges are fetched as several
        // dated 10-day chunks (see LoadFirmsHotspotsAsync), up to MaxFirmsDays.
        private const int MaxFirmsDays = 30;
        // Default 2, not 1: FIRMS days are UTC calendar days, so "1" means only today-so-far
        // in UTC (real check 2026-10-19 07:48 UTC: Kalimantan had 4649 VIIRS-SNPP hotspots
        // dated yesterday and none dated today - 1 day returned ~37 across all sources).
        // 2 = yesterday 00:00 UTC to now, the same window as the FIRMS website's "24HRS".
        private int _firmsDayRange = 2;
        public int FirmsDayRange
        {
            get => _firmsDayRange;
            set => SetProperty(ref _firmsDayRange, value);
        }

        // Search area = the current map view, or the extent of any one layer (e.g. the
        // work-site polygon) - plus FirmsBufferKm on every side. The old behaviour (exactly the
        // visible extent, 1 day) found nothing whenever the view was zoomed in on a small site.
        internal const string FirmsMapViewOption = "(map view)";
        public ObservableCollection<string> FirmsAreaOptions { get; } = new() { FirmsMapViewOption };

        private string _selectedFirmsArea = FirmsMapViewOption;
        public string SelectedFirmsArea
        {
            get => _selectedFirmsArea;
            set => SetProperty(ref _selectedFirmsArea, value);
        }

        private double _firmsBufferKm = 25;
        public double FirmsBufferKm
        {
            get => _firmsBufferKm;
            set => SetProperty(ref _firmsBufferKm, value);
        }

        // Called from SyncFavorites on every layer scan.
        private void RefreshFirmsAreaOptions(IEnumerable<string> layerNames)
        {
            FirmsAreaOptions.Clear();
            FirmsAreaOptions.Add(FirmsMapViewOption);
            foreach (var n in layerNames.Distinct())
                FirmsAreaOptions.Add(n);
            if (SelectedFirmsArea == null || !FirmsAreaOptions.Contains(SelectedFirmsArea))
                SelectedFirmsArea = FirmsMapViewOption;
        }

        private bool _isLoadingFirms;
        public bool IsLoadingFirms
        {
            get => _isLoadingFirms;
            set => SetProperty(ref _isLoadingFirms, value);
        }

        private string _firmsStatus = "";
        public string FirmsStatus
        {
            get => _firmsStatus;
            set => SetProperty(ref _firmsStatus, value);
        }

        private CancellationTokenSource _firmsCts;

        public ICommand LoadFirmsHotspotsCommand => new RelayCommand(async () => await LoadFirmsHotspotsAsync(), () => !IsLoadingFirms);
        public ICommand CancelFirmsCommand => new RelayCommand(() => _firmsCts?.Cancel(), () => IsLoadingFirms);

        private bool _isTestingFirmsKey;
        public bool IsTestingFirmsKey
        {
            get => _isTestingFirmsKey;
            set => SetProperty(ref _isTestingFirmsKey, value);
        }

        // Separate from "is FirmsMapKey filled in" - same reasoning TestKeyStatus (AI Vision
        // Validation) already documents: a key that's simply wrong looks identical to one
        // that's never been tried without an explicit confirmation.
        private string _firmsTestKeyStatus = "";
        public string FirmsTestKeyStatus
        {
            get => _firmsTestKeyStatus;
            set => SetProperty(ref _firmsTestKeyStatus, value);
        }

        public ICommand TestFirmsKeyCommand => new RelayCommand(async () => await TestFirmsKeyAsync(), () => !IsTestingFirmsKey && !string.IsNullOrWhiteSpace(FirmsMapKey));

        // FIRMS' own key-status endpoint (mapkey_status) - a valid key returns a flat JSON
        // object with a transaction_limit field; an invalid one doesn't, so that field's
        // presence is what "valid" is checked against rather than parsing for a specific
        // error message that isn't documented anywhere.
        private async Task TestFirmsKeyAsync()
        {
            IsTestingFirmsKey = true;
            FirmsTestKeyStatus = Tr("Testing...", "Menguji...");
            try
            {
                var url = $"https://firms.modaps.eosdis.nasa.gov/mapserver/mapkey_status/?MAP_KEY={FirmsMapKey}";
                var json = await FirmsHttp.GetStringAsync(url);
                using var doc = JsonDocument.Parse(json);
                if (doc.RootElement.TryGetProperty("transaction_limit", out var limitEl))
                {
                    var used = doc.RootElement.TryGetProperty("current_transactions", out var usedEl) ? usedEl.ToString() : "?";
                    FirmsTestKeyStatus = Tr($"OK: valid key, {used}/{limitEl} transactions used (resets every 10 min).",
                        $"OK: key valid, {used}/{limitEl} transaksi terpakai (reset tiap 10 menit).");
                }
                else
                {
                    FirmsTestKeyStatus = Tr($"Invalid key - server response: {json.Trim()}", $"Key tidak valid - respons server: {json.Trim()}");
                }
            }
            catch (Exception ex)
            {
                FirmsTestKeyStatus = Tr($"Failed: {ex.Message}", $"Gagal: {ex.Message}");
            }
            finally
            {
                IsTestingFirmsKey = false;
            }
        }

        // AOI is always the current map view's own extent - no separate layer picker, since
        // "hotspots over whatever I'm currently looking at" is the common case and it keeps
        // this feature to one click instead of an extra dropdown.
        private async Task LoadFirmsHotspotsAsync()
        {
            IsLoadingFirms = true;
            FirmsStatus = Tr("Loading fire hotspots...", "Memuat titik panas...");
            _firmsCts = new CancellationTokenSource();
            try
            {
                if (string.IsNullOrWhiteSpace(FirmsMapKey))
                {
                    FirmsStatus = Tr("No FIRMS MAP_KEY set - add one on the Settings tab (free at firms.modaps.eosdis.nasa.gov).",
                        "MAP_KEY FIRMS belum diisi - tambahkan di tab Settings (gratis di firms.modaps.eosdis.nasa.gov).");
                    return;
                }
                if (MapView.Active == null)
                {
                    FirmsStatus = Tr("No active map view. Open a map first.", "Tidak ada map view aktif. Buka map dulu.");
                    return;
                }
                var project = Project.Current;
                if (project == null)
                {
                    FirmsStatus = Tr("No open ArcGIS Pro project. Create or open one first.", "Tidak ada project ArcGIS Pro yang terbuka. Buat atau buka satu dulu.");
                    return;
                }

                var map = MapView.Active.Map;
                var areaLayer = SelectedFirmsArea;
                var extent = await QueuedTask.Run(() =>
                {
                    Envelope source = null;
                    if (areaLayer == null || areaLayer == FirmsMapViewOption)
                        source = MapView.Active.Extent;
                    else
                        source = map.GetLayersAsFlattenedList().FirstOrDefault(l => l.Name == areaLayer)?.QueryExtent();
                    if (source == null || source.IsEmpty) return null;
                    return GeometryEngine.Instance.Project(source, SpatialReferences.WGS84) as Envelope;
                });
                // GeometryEngine.Project can come back with a non-null Envelope that's still
                // garbage (NaN, or coordinates outside valid lat/lon range) if the map's own
                // spatial reference makes the current view's extent fall outside where that
                // projection is well-defined (e.g. a UTM-zone map zoomed out to a
                // near-world view - UTM math breaks down far from its own central meridian).
                // Sending that straight to FIRMS would silently come back with zero rows
                // instead of a clear reason why - caught here instead.
                bool ValidLon(double v) => !double.IsNaN(v) && v >= -180 && v <= 180;
                bool ValidLat(double v) => !double.IsNaN(v) && v >= -90 && v <= 90;
                if (extent == null || !ValidLon(extent.XMin) || !ValidLon(extent.XMax) || !ValidLat(extent.YMin) || !ValidLat(extent.YMax))
                {
                    FirmsStatus = Tr(
                        "That area didn't convert to a valid lat/lon box - zoom to your actual site first, or pick a layer (this can happen zoomed out to a world view on a UTM-projected map).",
                        "Area itu tidak bisa dikonversi jadi kotak lat/lon yang valid - zoom dulu ke lokasi kerja Anda, atau pilih sebuah layer (bisa terjadi kalau map ter-zoom keluar ke tampilan dunia pada map berproyeksi UTM).");
                    return;
                }

                // Pad by FirmsBufferKm on every side (1 deg lat ~ 111.32 km; a degree of longitude
                // shrinks with cos(lat)). Also what makes a single-point layer usable as an area.
                var bufferKm = Math.Max(0, FirmsBufferKm);
                var midLat = (extent.YMin + extent.YMax) / 2;
                var dLat = bufferKm / 111.32;
                var dLon = bufferKm / (111.32 * Math.Max(0.05, Math.Cos(midLat * Math.PI / 180)));
                var west = Math.Max(-180, extent.XMin - dLon);
                var east = Math.Min(180, extent.XMax + dLon);
                var south = Math.Max(-90, extent.YMin - dLat);
                var north = Math.Min(90, extent.YMax + dLat);
                if (west >= east || south >= north)
                {
                    FirmsStatus = Tr("The search area is empty - set a buffer above 0 km.", "Area pencarian kosong - isi buffer lebih dari 0 km.");
                    return;
                }

                var dayRange = Math.Clamp(FirmsDayRange, 1, MaxFirmsDays);
                var bbox = FormattableString.Invariant($"{west:F4},{south:F4},{east:F4},{north:F4}");
                var sourcesToQuery = SelectedFirmsSource == AllViirsSource ? AllSources : new[] { SelectedFirmsSource };

                // <=10 days: one undated request per source (ends today, FIRMS' own default).
                // Longer: dated 10-day chunks, each covering [start .. start+days-1] (FIRMS Area
                // API semantics when a date is given), newest chunk first.
                var today = DateTime.UtcNow.Date;
                var windows = new List<(string Date, int Days)>();
                if (dayRange <= 10)
                    windows.Add((null, dayRange));
                else
                    for (int done = 0; done < dayRange; done += 10)
                    {
                        var n = Math.Min(10, dayRange - done);
                        windows.Add((today.AddDays(-(done + n - 1)).ToString("yyyy-MM-dd", CultureInfo.InvariantCulture), n));
                    }

                // Fired off together (4 at a time) instead of one after another - each is an
                // independent HTTP round-trip, so the wait is the slowest one, not the sum (real
                // complaint, 2026-08-26: "loading agak lama"). The cap keeps a 30-day x 4-source
                // query from opening 12 connections at once against FIRMS' transaction limit.
                var total = sourcesToQuery.Length * windows.Count;
                FirmsStatus = Tr($"Loading {sourcesToQuery.Length} source(s), {dayRange} day(s)...", $"Memuat {sourcesToQuery.Length} source, {dayRange} hari...");
                using var gate = new SemaphoreSlim(4);
                async Task<(string Source, List<FirmsHotspot> Rows, bool Failed)> FetchAsync(string source, string date, int days)
                {
                    await gate.WaitAsync(_firmsCts.Token);
                    try
                    {
                        var url = $"https://firms.modaps.eosdis.nasa.gov/api/area/csv/{FirmsMapKey}/{source}/{bbox}/{days}" + (date == null ? "" : $"/{date}");
                        var csv = await FirmsHttp.GetStringAsync(url, _firmsCts.Token);
                        // A bad key or bad params comes back as a plain-text one-liner (e.g.
                        // "Invalid MAP_KEY") instead of CSV - catch that before trying to
                        // parse it as data rows. One request erroring shouldn't sink a merged
                        // query over several, so it only marks that source failed (same as
                        // sgis's FirmsRefreshWorker) - it still aborts below if literally every
                        // request failed.
                        if (!csv.Contains(',')) return (source, new List<FirmsHotspot>(), true);
                        return (source, ParseFirmsCsv(csv), false);
                    }
                    catch (Exception) when (total > 1 && !_firmsCts.IsCancellationRequested)
                    {
                        return (source, new List<FirmsHotspot>(), true);
                    }
                    finally { gate.Release(); }
                }

                var results = await Task.WhenAll(sourcesToQuery.SelectMany(src => windows.Select(w => FetchAsync(src, w.Date, w.Days))));
                var rows = results.SelectMany(r => r.Rows).ToList();
                var failedSources = results.Where(r => r.Failed).Select(r => r.Source).Distinct().ToList();
                var perSource = string.Join(", ", sourcesToQuery.Select(src => $"{src.Replace("_NRT", "")}: {results.Where(r => r.Source == src).Sum(r => r.Rows.Count)}"));
                if (rows.Count == 0 && results.All(r => r.Failed))
                {
                    FirmsStatus = Tr($"FIRMS error on every source queried ({string.Join(", ", failedSources)}).",
                        $"Error FIRMS di semua source yang di-query ({string.Join(", ", failedSources)}).");
                    return;
                }

                if (rows.Count == 0)
                {
                    // Shows the actual lat/lon box that was searched - a genuine "no fires
                    // this week" and "the extent used was nowhere near where you meant" look
                    // identical otherwise, and only one of them means try a wider day range.
                    var areaNote = FormattableString.Invariant($" (area searched: {south:F2},{west:F2} to {north:F2},{east:F2}, incl. {bufferKm:F0} km buffer, last {dayRange} day(s) - try a bigger buffer or more days)");
                    FirmsStatus = Tr($"Done: no fire hotspots found for this area/date range.{areaNote}",
                        $"Selesai: tidak ada titik panas ditemukan untuk area/rentang tanggal ini.{areaNote}");
                    return;
                }

                var stamp = DateTime.Now.ToString("yyyyMMdd_HHmmss");
                var outputFc = Path.Combine(project.DefaultGeodatabasePath, $"FirmsHotspots_{stamp}");

                var created = await CreateFirmsFeatureClassAsync(outputFc, SpatialReferences.WGS84);
                if (!created)
                {
                    FirmsStatus = Tr("Failed to create the hotspot feature class.", "Gagal membuat feature class titik panas.");
                    return;
                }

                await QueuedTask.Run(() =>
                {
                    InsertFirmsRows(outputFc, rows);
                    if (LayerFactory.Instance.CreateLayer(new Uri(outputFc), map, layerName: Path.GetFileName(outputFc)) is not FeatureLayer newLayer)
                        return;
                    newLayer.SetRenderer(BuildHeatMapRenderer());
                });

                var failedNote = failedSources.Count == 0 ? "" :
                    Tr($" ({string.Join(", ", failedSources)} failed, rest OK.)", $" ({string.Join(", ", failedSources)} gagal, sisanya OK.)");
                FirmsStatus = Tr($"Done: {rows.Count} fire hotspot(s) loaded, last {dayRange} day(s), area incl. {bufferKm:F0} km buffer [{perSource}].{failedNote}",
                    $"Selesai: {rows.Count} titik panas dimuat, {dayRange} hari terakhir, area + buffer {bufferKm:F0} km [{perSource}].{failedNote}");
            }
            catch (OperationCanceledException)
            {
                FirmsStatus = Tr("Cancelled.", "Dibatalkan.");
            }
            catch (HttpRequestException ex)
            {
                FirmsStatus = Tr($"Network error: {ex.Message}", $"Error jaringan: {ex.Message}");
            }
            catch (Exception ex)
            {
                FirmsStatus = Tr($"Unexpected error: {ex.Message}", $"Error tak terduga: {ex.Message}");
            }
            finally
            {
                _firmsCts?.Dispose();
                _firmsCts = null;
                IsLoadingFirms = false;
            }
        }

        // Draws density instead of individual dots - a real request after seeing a NASA-
        // style filled heat blob image, vs. this layer's previous discrete colored points.
        // Field = "" counts each point once (not weighted by any numeric column, e.g. FRP -
        // a plain count-density read is what the reference image showed).
        // AutoAdjustPixelIntensity = true instead of a fixed MaxPixelIntensity - lets the
        // renderer self-scale to whatever's actually visible rather than needing this code
        // to pre-compute a density statistic across the loaded points.
        private CIMHeatMapRenderer BuildHeatMapRenderer()
        {
            // Leaving ColorScheme unset turned out to fall back to grayscale, not the
            // red/orange/yellow "hot" look expected (confirmed 2026-08-26 - a real run came
            // back black-and-white) - built explicitly instead of relying on an assumed
            // default. Two linear segments (dark red->orange, orange->yellow) chained via
            // CIMMultipartColorRamp for the classic heat-map gradient.
            CIMColor Rgb(int r, int g, int b) => ColorFactory.Instance.CreateRGBColor(r, g, b);
            var redToOrange = new CIMLinearContinuousColorRamp { FromColor = Rgb(128, 0, 0), ToColor = Rgb(255, 140, 0) };
            var orangeToYellow = new CIMLinearContinuousColorRamp { FromColor = Rgb(255, 140, 0), ToColor = Rgb(255, 255, 0) };

            return new CIMHeatMapRenderer
            {
                Field = "",
                Radius = 15,
                RendererQuality = 8,
                AutoAdjustPixelIntensity = true,
                ColorScheme = new CIMMultipartColorRamp
                {
                    ColorRamps = new CIMColorRamp[] { redToOrange, orangeToYellow },
                    Weights = new[] { 0.5, 0.5 },
                },
                // The Contents pane swatch showed a bare gradient bar with no indication of
                // which end means what (real report, 2026-08-26) - these three are exactly
                // what the CIM model provides for that, no custom legend code needed.
                Heading = Tr("Hotspot point density", "Kepadatan titik panas"),
                MinLabel = Tr("Fewer/sparser points", "Titik lebih sedikit/jarang"),
                MaxLabel = Tr("More/denser points", "Titik lebih banyak/padat"),
            };
        }

        private sealed record FirmsHotspot(double Lat, double Lon, string AcqDate, string AcqTime, string Confidence, double Frp, string Satellite, string DayNight);

        // VIIRS' confidence column is already categorical (l/n/h) - MODIS' is a 0-100
        // percentage instead. Bucketed here into the same l/n/h scale (FIRMS' own published
        // MODIS tiers: <30 low, 30-80 nominal, >80 high) so the Confidence field stays
        // consistently readable in the attribute table regardless of which source a row
        // came from, even though the layer's own symbology (BuildHeatMapRenderer) is
        // density-based now rather than keyed on this field.
        private static string NormalizeConfidence(string raw)
        {
            var trimmed = raw.Trim().ToLowerInvariant();
            if (trimmed is "h" or "l" or "n") return trimmed;
            if (double.TryParse(trimmed, NumberStyles.Float, CultureInfo.InvariantCulture, out var pct))
                return pct > 80 ? "h" : pct < 30 ? "l" : "n";
            return "n";
        }

        // FIRMS' CSV has no quoted/embedded-comma fields, so a plain split is enough - no
        // CSV library needed. Column order differs between VIIRS and MODIS sources, so
        // columns are looked up by header name instead of a fixed index.
        private static List<FirmsHotspot> ParseFirmsCsv(string csv)
        {
            var lines = csv.Split('\n', StringSplitOptions.RemoveEmptyEntries);
            var result = new List<FirmsHotspot>();
            if (lines.Length < 2) return result;

            var header = lines[0].TrimEnd('\r').Split(',');
            int Idx(string name) => Array.IndexOf(header, name);
            int latIdx = Idx("latitude"), lonIdx = Idx("longitude"), dateIdx = Idx("acq_date"), timeIdx = Idx("acq_time"),
                confIdx = Idx("confidence"), frpIdx = Idx("frp"), satIdx = Idx("satellite"), dnIdx = Idx("daynight");
            if (latIdx < 0 || lonIdx < 0) return result;

            string Field(string[] cols, int idx) => idx >= 0 && idx < cols.Length ? cols[idx] : "";

            for (int i = 1; i < lines.Length; i++)
            {
                var cols = lines[i].TrimEnd('\r').Split(',');
                if (cols.Length <= Math.Max(latIdx, lonIdx)) continue;
                if (!double.TryParse(cols[latIdx], NumberStyles.Float, CultureInfo.InvariantCulture, out var lat)) continue;
                if (!double.TryParse(cols[lonIdx], NumberStyles.Float, CultureInfo.InvariantCulture, out var lon)) continue;
                double.TryParse(Field(cols, frpIdx), NumberStyles.Float, CultureInfo.InvariantCulture, out var frp);

                result.Add(new FirmsHotspot(lat, lon, Field(cols, dateIdx), Field(cols, timeIdx),
                    NormalizeConfidence(Field(cols, confIdx)), frp, Field(cols, satIdx), Field(cols, dnIdx)));
            }
            return result;
        }

        // Schema only (CreateFeatureclass + AddField GP tools, same pattern
        // FlightMissionPlanner.cs's CreateWaypointFeatureClassAsync already uses) - rows are
        // written afterward with a plain InsertCursor, since GP tools have no way to take
        // "here are N parsed CSV rows" as an input.
        private static async Task<bool> CreateFirmsFeatureClassAsync(string fc, SpatialReference sr)
        {
            var gdb = Path.GetDirectoryName(fc);
            var name = Path.GetFileName(fc);
            var createResult = await Geoprocessing.ExecuteToolAsync("management.CreateFeatureclass",
                Geoprocessing.MakeValueArray(gdb, name, "POINT", "", "DISABLED", "DISABLED", sr),
                null, cancelToken: null, flags: GPExecuteToolFlags.RefreshProjectItems);
            if (createResult.IsFailed) return false;

            foreach (var (field, type) in new[] { ("AcqDate", "TEXT"), ("AcqTime", "TEXT"), ("Confidence", "TEXT"),
                ("FRP", "DOUBLE"), ("Satellite", "TEXT"), ("DayNight", "TEXT") })
            {
                var addResult = await Geoprocessing.ExecuteToolAsync("management.AddField",
                    Geoprocessing.MakeValueArray(fc, field, type),
                    null, cancelToken: null, flags: GPExecuteToolFlags.RefreshProjectItems);
                if (addResult.IsFailed) return false;
            }
            return true;
        }

        // Must run on the MCT (QueuedTask).
        private static void InsertFirmsRows(string fc, List<FirmsHotspot> rows)
        {
            using var geodatabase = new Geodatabase(new FileGeodatabaseConnectionPath(new Uri(Path.GetDirectoryName(fc))));
            using var featureClass = geodatabase.OpenDataset<ArcGIS.Core.Data.FeatureClass>(Path.GetFileName(fc));
            using var insertCursor = featureClass.CreateInsertCursor();
            var shapeField = featureClass.GetDefinition().GetShapeField();
            foreach (var r in rows)
            {
                using var rowBuffer = featureClass.CreateRowBuffer();
                rowBuffer[shapeField] = MapPointBuilderEx.CreateMapPoint(r.Lon, r.Lat, SpatialReferences.WGS84);
                rowBuffer["AcqDate"] = r.AcqDate;
                rowBuffer["AcqTime"] = r.AcqTime;
                rowBuffer["Confidence"] = r.Confidence;
                rowBuffer["FRP"] = r.Frp;
                rowBuffer["Satellite"] = r.Satellite;
                rowBuffer["DayNight"] = r.DayNight;
                insertCursor.Insert(rowBuffer);
            }
            insertCursor.Flush();
        }
    }
}

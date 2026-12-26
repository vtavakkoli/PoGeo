const collection = document.querySelector("#collection");
const color = document.querySelector("#color");
const statusLine = document.querySelector("#status");
const base = document.querySelector("#base");
const reset = document.querySelector("#reset");
const view = { center: [16.3731, 48.2085], zoom: 11 };
let map;

async function getJSON(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`API returned ${response.status}`);
  return response.json();
}

async function render() {
  collection.disabled = true;
  try {
    const style = await getJSON(`/collections/${collection.value}/style.json`);
    color.value = style.layers.find(layer => layer.type === "circle").paint["circle-color"];
    style.sources.streets = {
      type: "raster", tileSize: 256, maxzoom: 19,
      tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
      attribution: '<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>'
    };
    style.layers.unshift({
      id: "streets", type: "raster", source: "streets",
      layout: { visibility: base.checked ? "visible" : "none" },
      paint: { "raster-saturation": -0.75, "raster-opacity": 0.75 }
    });
    if (map) map.remove();
    map = new maplibregl.Map({ container: "map", ...view, style });
    map.addControl(new maplibregl.NavigationControl());
    map.on("error", event => { statusLine.textContent = event.error.message; });
    map.on("load", () => { color.disabled = reset.disabled = false; });
    map.on("idle", () => {
      const features = map.queryRenderedFeatures({ layers: ["circle", "line", "fill"] });
      statusLine.textContent = `${features.length} rendered · zoom ${map.getZoom().toFixed(1)}`;
    });
    map.on("click", event => {
      const [hit] = map.queryRenderedFeatures(event.point, { layers: ["circle", "line", "fill"] });
      if (!hit) return;
      const body = document.createElement("div");
      for (const [key, value] of Object.entries(hit.properties)) {
        const row = document.createElement("p");
        row.textContent = `${key}: ${value}`;
        body.append(row);
      }
      new maplibregl.Popup().setLngLat(event.lngLat).setDOMContent(body).addTo(map);
    });
  } catch (error) {
    statusLine.textContent = error.message;
  } finally {
    collection.disabled = false;
  }
}

collection.onchange = render;
color.oninput = () => {
  for (const kind of ["circle", "line", "fill"]) {
    map.setPaintProperty(kind, kind + "-color", color.value);
  }
};
base.onchange = () => map?.setLayoutProperty("streets", "visibility", base.checked ? "visible" : "none");
reset.onclick = () => map.easeTo(view);

getJSON("/collections").then(({ collections }) => {
  for (const item of collections.filter(c => c.provider === "postgis")) {
    collection.add(new Option(item.title, item.id));
  }
  if (collection.length) return render();
  statusLine.textContent = "No PostGIS layers available";
}).catch(error => { statusLine.textContent = error.message; });

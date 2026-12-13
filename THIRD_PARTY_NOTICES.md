# Third-party notices

The [MIT License](LICENSE) covers the source code written for this project. It
does not change the terms of the components below, which are bundled in this
repository or installed alongside it.

## Bundled in this repository

| File | What it is | Terms |
|---|---|---|
| `backend/sawit_detector.onnx` | Oil palm detector: a YOLOv8n model trained by the author. | Architecture and training code from [Ultralytics](https://github.com/ultralytics/ultralytics), licensed **AGPL-3.0**. Ultralytics treats models trained with its framework as covered by the same license, so treat this file as **AGPL-3.0**, not MIT, and see their [licensing page](https://www.ultralytics.com/license) for commercial use. Training images came from the Roboflow Universe dataset `nur-byq0f/palm-detection-4qh3m` (**CC BY 4.0**, attribution required: dataset by `nur-byq0f` on Roboflow Universe). |
| `backend/road_unet.onnx` | Road centerline segmentation, trained by the author with [`segmentation_models_pytorch`](https://github.com/qubvel-org/segmentation_models.pytorch) (MIT) via `backend/training/road_segmentation_massachusetts.ipynb`. | Trained on the [Massachusetts Roads Dataset](https://www.cs.toronto.edu/~vmnih/data/) (Mnih, 2013). The dataset's own terms apply to the weights; confirm them at the source before commercial use. Experimental and opt-in. |
| `src/TreeCounterAddin/tessdata/eng.traineddata` | English OCR language data for Photo Coordinate OCR. | [tesseract-ocr/tessdata](https://github.com/tesseract-ocr/tessdata), **Apache-2.0**. |

## NuGet dependency

| Package | Terms |
|---|---|
| [`Tesseract` 5.2.0](https://github.com/charlesw/tesseract) (.NET wrapper, ships the Tesseract and Leptonica native libraries) | Apache-2.0 (Tesseract), BSD-2-Clause (Leptonica) |

## Not redistributed

- **ArcGIS Pro SDK and ArcGIS Pro's Python environment** (`ArcGIS.Desktop.*`,
  `arcpy`, `arcgispro-py3`) are Esri software. The project references them
  from a local ArcGIS Pro installation and does not include them. Using the
  add-in requires your own ArcGIS Pro license.
- **Python packages** installed by the user into Pro's environment:
  `numpy`, `scipy`, `scikit-image`, `onnxruntime`, `Pillow`, and (for PDF
  tools) `pypdfium2`. Each is under its own permissive license.
- **NASA FIRMS** fire data is fetched at runtime with the user's own
  `MAP_KEY` and is subject to [NASA's data policy](https://www.earthdata.nasa.gov/engage/open-data-services-software-policies).
- **AI vision providers** (Gemini, OpenAI, Claude) are optional and use the
  user's own API key and each provider's terms.

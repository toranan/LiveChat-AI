from chat_cut.youtube import (
    extract_most_replayed_markers,
    extract_ytinitialdata,
    normalize_youtube_url,
    select_replay_candidates,
)


def test_normalize_youtube_url() -> None:
    assert (
        normalize_youtube_url("https://youtu.be/abc123xyz89")
        == "https://www.youtube.com/watch?v=abc123xyz89"
    )
    assert (
        normalize_youtube_url("https://www.youtube.com/shorts/abc123xyz89")
        == "https://www.youtube.com/watch?v=abc123xyz89"
    )


def test_extract_most_replayed_markers_from_html() -> None:
    html = """
    <html><body><script>
    var ytInitialData = {
      "playerOverlays": {
        "playerOverlayRenderer": {
          "decoratedPlayerBarRenderer": {
            "decoratedPlayerBarRenderer": {
              "playerBar": {
                "multiMarkersPlayerBarRenderer": {
                  "markersMap": [
                    {
                      "key": "HEATSEEKER",
                      "value": {
                        "heatmap": {
                          "heatmapRenderer": {
                            "heatMarkers": [
                              {
                                "heatMarkerRenderer": {
                                  "timeRangeStartMillis": 0,
                                  "markerDurationMillis": 2580,
                                  "heatMarkerIntensityScoreNormalized": 0.11
                                }
                              },
                              {
                                "heatMarkerRenderer": {
                                  "timeRangeStartMillis": 2580,
                                  "markerDurationMillis": 2580,
                                  "heatMarkerIntensityScoreNormalized": 0.87
                                }
                              }
                            ]
                          }
                        }
                      }
                    }
                  ]
                }
              }
            }
          }
        }
      }
    };
    </script></body></html>
    """
    data = extract_ytinitialdata(html)
    markers = extract_most_replayed_markers(data)

    assert len(markers) == 2
    assert markers[1].start_sec == 2.58
    assert markers[1].score == 0.87


def test_select_replay_candidates_prefers_high_scores_with_gap() -> None:
    html = """
    <script>
    var ytInitialData = {
      "x": {
        "heatMarkers": [
          {"heatMarkerRenderer": {"timeRangeStartMillis": 0, "markerDurationMillis": 10000, "heatMarkerIntensityScoreNormalized": 0.2}},
          {"heatMarkerRenderer": {"timeRangeStartMillis": 10000, "markerDurationMillis": 10000, "heatMarkerIntensityScoreNormalized": 0.9}},
          {"heatMarkerRenderer": {"timeRangeStartMillis": 50000, "markerDurationMillis": 10000, "heatMarkerIntensityScoreNormalized": 0.8}}
        ]
      }
    };
    </script>
    """
    markers = extract_most_replayed_markers(extract_ytinitialdata(html))
    candidates = select_replay_candidates(
        markers,
        duration_sec=120.0,
        clip_duration_sec=30.0,
        max_clips=2,
        min_gap_sec=25.0,
    )

    assert len(candidates) == 2
    assert candidates[0].source == "most_replayed"
    assert candidates[0].peak_sec == 15.0
    assert candidates[1].peak_sec == 55.0

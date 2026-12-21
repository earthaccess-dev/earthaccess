---
title: 'earthaccess: A Python Library for Simplified Discovery and Access of NASA Earth Science Data'
tags:
  - Python
  - Earth science
  - remote sensing
  - data access
  - cloud computing
  - NASA
  - open science
authors:
  - given-names: "Andrew P."
    surname: "Barrett"
    orcid: 0000-0003-4394-5445
    affiliation: "1"
  - given-names: "Chris"
    surname: "Battisto"
    orcid: 0000-0002-9608-3634
    affiliation: "2"
  - given-names: "James"
    surname: "Bourbeau"
    orcid: 0000-0003-2164-7789
    affiliation: "3"
  - given-names: "Ian"
    surname: "Carroll"
    orcid: 0000-0002-3616-810X
    affiliation: "4, 14"
  - given-names: "Chuck"
    surname: "Daniels"
    affiliation: "5"
  - given-names: "Matt"
    surname: "Fisher"
    orcid: 0000-0003-3260-5445
    affiliation: "6"
  - given-names: "Daniel E."
    surname: "Kaufman"
    orcid: 0000-0002-1487-7298
    affiliation: "7, 8"
  - given-names: "Joseph H."
    surname: "Kennedy"
    orcid: 0000-0002-9348-693X
    affiliation: "9"
  - given-names: "Luis"
    surname: "Lopez"
    orcid: 0000-0003-4896-3263
    affiliation: "1"
  - given-names: "Julia S."
    surname: "Lowndes"
    orcid: 0000-0003-1682-3872
    affiliation: "10"
  - given-names: "Jessica"
    surname: "Scheick"
    orcid: 0000-0002-3421-4459
    affiliation: "11, 12"
  - given-names: "Amy"
    surname: "Steiker"
    orcid: 0000-0002-3039-0260
    affiliation: "1"
  - given-names: "Sherwin"
    surname: "Varghese"
    orcid: 0009-0005-7030-213X
    affiliation: "13"
affiliations:
 - name: "National Snow and Ice Data Center (NSIDC), Cooperative Institute for Research in Environmental Sciences (CIRES), University of Colorado Boulder, Boulder, CO, USA"
   index: 1
   ror: 00bxr0z07
 - name: "NASA Goddard Space Flight Center, Goddard Earth Sciences Data and Information Services Center (GES DISC), Greenbelt, MD, USA"
   index: 2
   ror: 0171mag52
 - name: "Coiled Computing, Inc."
   index: 3
 - name: "Ocean Ecology Lab, NASA Goddard Space Flight Center, Greenbelt, MD, USA"
   index: 4
   ror: 0171mag52
 - name: "Development Seed"
   index: 5
 - name: "Schmidt Center for Data Science and Environment (DSE), University of California Berkeley"
   index: 6
   ror: "01an7q238"
 - name: "NASA Langley Research Center, Atmospheric Science Data Center (ASDC), Hampton, VA, USA"
   index: 7
   ror: 0399mhs52
 - name: "Booz Allen Hamilton, Inc., McLean, VA, USA"
   index: 8
   ror: 051rcp357
 - name: "Alaska Satellite Facility, Geophysical Institute, University of Alaska Fairbanks, Fairbanks, AK, USA"
   index: 9
   ror: 01j7nq853
 - name: "Openscapes and National Center for Ecological Analysis and Synthesis (NCEAS), University of California Santa Barbara, Santa Barbara, CA, USA"
   index: 10
   ror: 02t274463
 - name: "University of New Hampshire, Durham, NH, USA"
   index: 11
   ror: 01rmh9n78
 - name: "eScience Institute, University of Washington, Seattle, WA, USA"
   index: 12
   ror: 00cvxb145
 - name: "Independent Contributor"
   index: 13
 - name: "GESTAR II, University of Maryland Baltimore County, Baltimore, MD, USA"
   index: 14
   ror: 02qskvh78
date: 8 December 2026
bibliography: paper.bib
---

# Summary

`earthaccess` is an open-source Python library that simplifies discovery,
authentication, and access of NASA Earth science data. NASA's Earth Science Data and
Information System Project distributes over 100 petabytes of satellite imagery, climate
records, atmospheric measurements, and other geospatial data across 11 Distributed
Active Archive Centers (DAACs) [@nasa_earthdata; @nasa_esds_data_metrics]. With a few
lines of code, `earthaccess` authenticates with NASA's Earthdata Login (EDL)
[@nasa_edl], searches NASA's Common Metadata Repository (CMR) [@nasa_cmr], and retrieves
data by HTTPS download or direct Amazon Web Services (AWS) S3 access. It can also stream
files into analysis libraries using `fsspec` [@fsspec] and construct virtual Zarr stores
from archival HDF5 and NetCDF4 files using DMR++ metadata [@dmrpp], `VirtualiZarr`
[@virtualizarr], and `kerchunk` [@kerchunk].


# Statement of need

NASA's Earth science data serve over 14 million researchers, educators, and
decision-makers [@nasa_esds_data_metrics], but the complexity of the underlying data
infrastructure presents a significant barrier to scientific productivity. A typical
workflow requires: (1) searching the CMR API for relevant datasets; (2) parsing the
returned metadata for granule access URLs; (3) authenticating with Earthdata Login while
maintaining authenticated sessions that handle cross-domain redirects; (4) obtaining and
renewing temporary AWS S3 credentials when computing in the same AWS region as the data;
and (5) downloading the data over HTTPS, streaming it from S3, or passing it to a
third-party package for customization services. Each step requires knowledge of a
different API and invites error, and DAAC-specific configurations compound the
challenge.

NASA's Earthdata Cloud added a choice between downloading over the public internet and
direct S3 access from within the same AWS region (`us-west-2`), which offers higher
throughput and avoids egress costs. Both use HTTP, differing in how requests are routed
and billed, and may be mixed in one workflow. NASA Openscapes workshops
[@nasa_openscapes; @lowndes2019] made the need for simpler tools evident, while
developers supporting these communities were writing the same access code across many
applications and repairing each copy whenever CMR changed. `earthaccess`, a community
project, addresses this gap with a uniform interface regardless of where data are
stored, handling authentication, credentials, and tokens behind the scenes.

The target audience spans Earth science and its applications, from atmospheric
scientists to disaster response practitioners, educators, and application developers.
New Python users need only `login()`, `search_data()`, and `download()`; advanced users
gain direct S3 access, streaming file handles, and virtual datasets.


# State of the field

Existing tools each address part of this workflow, or the full workflow for a subset of
NASA's data holdings:

- **python-cmr** [@python_cmr] wraps the CMR API for search (step 1 above).
  `earthaccess` builds on it, adding a registry of NASA's DAACs (mapping each to its CMR
  provider IDs and S3 credential endpoints), cloud-hosting filters, and rich result
  objects that simplify working with metadata (step 2). `python-cmr` does not handle
  authentication, download, or cloud access (steps 3 to 5), areas where we observed
  workshop participants having difficulty.

- **asf_search** [@asf_search] handles search, authentication, and access (steps 1 to 5)
  but is tailored to synthetic aperture radar (SAR) data, whereas `earthaccess` is
  mission- and domain-agnostic. The two emerged around the same time from similar
  challenges.

- **icepyx** [@icepyx] solves the same general problem for ICESat-2 [@icesat2] data.
  Established about a year before `earthaccess`, it handles steps 1, 2, and 5 itself and
  now uses `earthaccess` for authentication.

- **earthdatalogin** [@earthdatalogin_r] provides complementary authentication and
  access functionality (steps 3 to 5) for R.

The scholarly contribution of `earthaccess` is therefore _integration_ across the full
breadth of NASA Earthdata: it composes `python-cmr`, `fsspec`, `s3fs` [@s3fs],
`VirtualiZarr`, and `kerchunk` rather than reinventing them, and contributes the
NASA-specific knowledge (DAAC configurations, credential endpoints, authentication
flows, and HTTPS-to-S3 link mapping) that binds them into a usable data access layer.


# Software design

`earthaccess` streamlines four data workflow components: **authentication** (EDL
credentials, redirect-safe HTTP sessions, and renewal of temporary S3 credentials);
**search** (DAAC-aware `python-cmr` queries returning metadata-preserving result
objects); **access** (one interface over HTTPS and direct S3 reads, yielding `fsspec`
file-like objects for libraries such as `xarray` [@xarray] or parallel, fault-tolerant
downloads); and optional **virtual datasets** (virtual Zarr stores built from DMR++
sidecar files for lazy, chunk-level reads of HDF5/NetCDF4 data). Because `earthaccess`
makes no assumptions about file format, it interoperates with the PyData and Pangeo
ecosystems without format- or mission-specific readers.

Four design decisions shape the library:

**Build on existing libraries.** For example, retrieving NASA's TEMPO Level-3 ozone
product [@tempo_o3tot_l3] from the Earthdata Cloud with `boto3` [@boto3], `requests`,
and `s3fs` alone takes about two dozen lines (excluding imports) to authenticate,
refresh S3 credentials, and serially transfer each granule; the `earthaccess` equivalent
is about four lines (`login()`, `search_data()`, `open()`, and passing the result to
`xarray`) and also handles discovery. With `fsspec` byte-range access, streaming one
variable across 28 granules and computing a summary statistic took roughly 45 seconds
versus 78 seconds to first download all 6.7 GB serially (medians of three runs on the
NASA-Openscapes `us-west-2` JupyterHub). Virtual stores built with `VirtualiZarr` from
precomputed chunk locations (e.g., DMR++, kerchunk, or icechunk metadata) can reduce
access time further.

**Contribute upstream.** Features that belong in a dependency are developed there:
advanced CMR queries in `python-cmr`, and parts of DMR++ parsing and multi-file virtual
datasets in `VirtualiZarr`. This limits scope creep and maintenance burden while
strengthening the wider ecosystem.

**Infrastructure-agnostic access.** The same code works locally or in the cloud,
reflecting researchers' varying stages of cloud adoption and computing needs:
`earthaccess` detects when it runs in AWS `us-west-2` and uses direct S3 access there,
and HTTPS elsewhere. Version 1.0.0 later replaced this detection with an explicit
opt-in.

**Flat, functional top-level API.** Primary operations are module-level functions,
minimizing conceptual overhead while keeping the underlying classes available to
advanced users.


# Research impact statement

**Publications.** `earthaccess` has been used in published research on multi-sensor
drought observations in forests [@andreadis2024] and tidal bore detection with SWOT data
[@arildsen2025]. Other studies use libraries that depend on `earthaccess` [e.g.,
@Scheick2025; @Xiahou2026; @Widlansky2025].

**Community adoption.** At least 300 public GitHub repositories depend on `earthaccess`
(as of 8 December 2026), including analysis workflows, tutorials, and downstream
libraries. It is distributed through PyPI and conda-forge and installed in cloud-hosted
Jupyter environments provided by NASA and partners. For example, `icepack`, a finite
element library for ice sheet and glacier modeling [@shapero2021], replaced its
hand-written National Snow and Ice Data Center (NSIDC) DAAC data-fetching routines,
hard-coded URLs, and custom authentication with `earthaccess` calls.

**Multi-institutional development.** Contributors span NASA DAACs (including ASDC, ASF,
GES DISC, LP DAAC, NSIDC DAAC, OB.DAAC, ORNL DAAC, and PO.DAAC), other federal and
academic institutions (USGS, NOAA, University of New Hampshire, University of Maryland,
UC Berkeley), private industry (Coiled, Development Seed), and independent contributors.

**NASA ecosystem.** `earthaccess` is featured in the NASA Earthdata tools catalog
(<https://www.earthdata.nasa.gov/data/tools/earthaccess>) and tutorials, and has been
presented at several American Geophysical Union (AGU) Annual Meetings, Earth Science
Information Partners (ESIP) meetings, and a NASA ESDS Tech Spotlight (see
<https://earthaccess.readthedocs.io>).


# AI usage disclosure

The project's contributor AI policy
(<https://earthaccess.readthedocs.io/en/latest/contributor/ai-policy/>) requires
disclosure of AI assistance, holds contributors responsible for understanding and being
able to explain code they submit, and prohibits fully autonomous AI-generated pull
requests. The version described here was developed with minimal generative AI
assistance: a few contributions, made before the policy was adopted, used GitHub Copilot
for code-review suggestions, changelog text, and CI configuration.

Claude (Sonnet 4.6, Opus 4.6, Opus 5, and Opus 5.5; Anthropic) assisted with drafting
and editorial revision of this manuscript, using the repository source code,
documentation, commit history, and project metadata as context. The authors reviewed,
revised, and verified all content and bear full responsibility for the submitted work.


# Acknowledgements

`earthaccess` was supported by NASA's Earth Science Data Systems (ESDS) program through
the NASA Openscapes project (NASA award #20-TWSC20-2-0003 “Openscapes: Enabling a new
era of science on the cloud, in response to the 2020 NASA ROSES Element E2”, Julie
Lowndes and Erin Robinson). We thank NASA Openscapes for the workshops and people-first
approach that motivated this work; NSIDC for hosting the repository during its initial
development; all contributors, many working on `earthaccess` as part of their jobs
within and beyond NASA, and those who advocate for that time; Allison Horst for the
`earthaccess` artwork; and Daniel Kaufman for leading this submission.


# References

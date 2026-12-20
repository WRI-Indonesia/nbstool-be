//! `v3/site_characterisation/general`: F02-P2 General, components 1.1 to 1.8.

#[cfg(feature = "db")]
pub mod administrative_boundaries;
pub mod deforestation_risk;
pub mod ecosystem_type;
pub mod historical_deforestation;
pub mod land_cover;
pub mod natural_disaster_risk;
#[cfg(feature = "db")]
pub mod protected_areas_wdpa;
pub mod run_general;
pub mod terrain_slope_elevation;

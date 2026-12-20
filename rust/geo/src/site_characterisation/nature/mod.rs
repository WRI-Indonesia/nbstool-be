//! `v3/site_characterisation/nature`: F02-P2 Nature, components 2.x.

pub mod conservation_significance;
pub mod endangered_trees;
pub mod forest_landscape_integrity;
pub mod habitat_area;
#[cfg(feature = "db")]
pub mod key_biodiversity_areas;
#[cfg(feature = "db")]
pub mod key_species_presence;
#[cfg(feature = "db")]
pub mod plant_species_occurrence;

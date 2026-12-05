import React from 'react';

const labels = {
  all: 'All commodities',
  power: 'Power',
  natural_gas: 'Natural gas',
  sewer: 'Sewer',
  water: 'Water',
};

export function commodityLabel(commodity) {
  return labels[commodity || 'all'];
}

export function CommoditySelect({ value, onChange }) {
  return <label className="validation-option">Commodity
    <select value={value} onChange={event => onChange(event.target.value)}>
      {Object.entries(labels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
    </select>
  </label>;
}

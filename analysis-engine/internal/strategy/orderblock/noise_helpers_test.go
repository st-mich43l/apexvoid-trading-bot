package orderblock

// capAt makes the entry-width formula resolve to exactly price (the spread term alone: 1 pip of spread times price/pip), the v15 absolute width the mechanism tests were written with.
func (c *Config) capAt(price float64) {
	c.EntryMaxWidthATR, c.SpreadPips = 1e-9, 1
	c.EntryMaxWidthSpreadMultiple = price / c.PipSize
}

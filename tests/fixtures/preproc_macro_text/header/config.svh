// #511: the skipped branch is in a header.
`define CAP_CLK clk_b
`ifdef FPGA
`undef CAP_CLK
`define CAP_CLK clk_a
`endif

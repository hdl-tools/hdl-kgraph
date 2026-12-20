// #279: a parsed model of the MMCM: its outputs are divider registers.
module MMCME2_BASE(input logic CLKIN1, output logic CLKOUT0, CLKOUT1);
  always_ff @(posedge CLKIN1) CLKOUT0 <= ~CLKOUT0;
  always_ff @(posedge CLKIN1) CLKOUT1 <= ~CLKOUT1;
endmodule

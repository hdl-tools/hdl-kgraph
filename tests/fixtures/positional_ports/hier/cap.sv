// #487: the module of an instance connected by position in another file.
module cap(
`ifdef SCAN
  input logic scan_en,
`endif
  input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

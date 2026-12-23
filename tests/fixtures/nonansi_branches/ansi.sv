// #444: a port in every branch of an `elsif chain of an ANSI list. No macro is
// defined.
module ansi_chain(
`ifdef FPGA
  inout d, input fpga,
`elsif ASIC
  output d, input asic,
`else
  input d, input dbg,
`endif
  output q
);
endmodule

// No copy is selected: both stay.
module ansi_unselected(
`ifdef FPGA
  input d,
`elsif ASIC
  inout d,
`endif
  output q
);
endmodule

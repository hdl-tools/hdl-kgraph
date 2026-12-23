// #488: ANSI ports that continue the one before them, around `ifdef branches.
// No macro is defined.
module plain (
  input logic [7:0] a,
`ifdef DBG
  output logic dbg0,
  dbg1,
`endif
  b
);
endmodule

module chain (
  input logic a,
`ifdef FPGA
  output logic [1:0] f,
`elsif ASIC
  g,
`else
  inout wire [3:0] h,
`endif
  b
);
endmodule

module chain_ifndef (
  input logic a,
`ifndef FPGA
  output logic [1:0] f,
`else
  g,
`endif
  b
);
endmodule

module nested (
  input logic a,
`ifdef DBG
  output logic [1:0] d0,
  `ifdef TRACE
  inout wire t,
  `else
  input logic [2:0] u,
  `endif
  d1,
`endif
  b
);
endmodule

// The compile that reads d1 has d0 before it, and none of the `else branch.
module again (
  input logic a,
`ifdef DBG
  output logic [1:0] d0,
`else
  input logic [2:0] s,
`endif
`ifdef DBG
  d1,
`endif
  b
);
endmodule

// The type of its own is continued, the direction is that of a.
module typed (
  input logic [7:0] a,
`ifdef DBG
  output logic d,
`endif
  logic [1:0] b, c
);
endmodule

module expression (
  input logic a,
`ifdef (FPGA && DBG)
  output logic [1:0] d,
`endif
  b
);
endmodule

module one_line (
  input logic a, `ifdef FPGA output logic [1:0] f, `elsif ASIC g, `else h, `endif b
);
endmodule

module included (
  input logic a,
`ifdef DBG
  `include "debug_ports.svh"
`endif
  b
);
endmodule

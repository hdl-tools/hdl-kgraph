// Redeclarations under `ifdef; no macro is defined (#450, the rule of #444).
module branches (clk, a, b, c, d, e
`ifdef DEBUG
  , dbg, dbg2
`endif
);
  input clk;
  // The skipped copy first, then last.
  output a;
`ifdef WIDE
  reg [7:0] a;
`else
  reg a;
`endif
  output b;
`ifndef WIDE
  reg b;
`else
  (* ASYNC_REG = "TRUE" *) reg [7:0] b;
`endif
  // Only a skipped branch redeclares it.
  output c;
`ifdef WIDE
  reg [7:0] c;
`endif
  // The port declaration itself is per branch.
`ifdef WIDE
  output [7:0] d;
`else
  output [1:0] d;
`endif
  reg d;
  // The only declarations left are the skipped ones.
`ifdef WIDE
  output [7:0] e;
  reg [7:0] e;
`endif
  // A port of the skipped branch only; a plain net of every other compile.
`ifdef DEBUG
  output dbg;
  output dbg2;
  reg [1:0] dbg2;
`endif
  reg dbg;
  always @(posedge clk) dbg <= a;
endmodule

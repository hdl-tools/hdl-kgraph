// A compile with SMALL keeps the first text of IDX and of RANGE.
`define IDX 0
`define RANGE 1:0
`define SAME 0
`ifndef SMALL
`undef IDX
`define IDX 1
`undef RANGE
`define RANGE 1:1
`undef SAME
`define SAME 1
`endif
// Control: every compile reads this one.
`undef SAME
`define SAME 1

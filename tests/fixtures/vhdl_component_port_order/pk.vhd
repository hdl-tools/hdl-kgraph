library ieee; use ieee.std_logic_1164.all;
package pk is
  component ea is port (q : out std_logic; d, ck : in std_logic); end component;
end;

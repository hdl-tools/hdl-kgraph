library ieee; use ieee.std_logic_1164.all;
entity ea is port (ck, d : in std_logic; q : out std_logic); end;
architecture rtl of ea is
begin
  process (ck) begin if rising_edge(ck) then q <= d; end if; end process;
end;
